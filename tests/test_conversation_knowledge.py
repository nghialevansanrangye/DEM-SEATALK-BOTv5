import tempfile
import unittest
from unittest.mock import Mock

from dem_bot import ai_settings
from dem_bot.commands import default_registry
from dem_bot.conversation import Conversation


class KnowledgeTests(unittest.TestCase):
    def test_general_answer_and_followup_without_action(self):
        with tempfile.TemporaryDirectory() as folder:
            ai_settings.save(folder, {'enabled': True, 'model': 'local'})
            model = Mock(return_value={'command': '', 'question': 'SUM cộng các số; ví dụ =SUM(A1:A5).'})
            chat = Conversation(folder, model)
            result = chat.route('user', 'Giải thích hàm SUM trong Excel', default_registry())
            self.assertEqual(result['code'], 'ai_chat')
            self.assertEqual(result['proposed_command'], '')
            self.assertFalse(chat.route('user', 'ok', default_registry())['ok'])
            chat.route('user', 'Cho ví dụ nữa', default_registry())
            messages = model.call_args.args[1]
            self.assertTrue(any(m['content'] == 'Giải thích hàm SUM trong Excel' for m in messages))
            self.assertIn('Không có truy cập Internet', messages[0]['content'])

    def test_question_cannot_become_business_action(self):
        with tempfile.TemporaryDirectory() as folder:
            ai_settings.save(folder, {'enabled': True, 'model': 'local'})
            model = Mock(return_value={'command': 'gửi mail', 'question': ''})
            chat = Conversation(folder, model)
            result = chat.route('user', 'Gửi mail WH là gì?', default_registry())
            self.assertFalse(result['ok'])
            self.assertFalse(chat.route('user', 'ok', default_registry())['ok'])
