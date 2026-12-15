import tempfile
import unittest
from unittest.mock import Mock

from dem_bot import ai_settings
from dem_bot.commands import default_registry
from dem_bot.conversation import Conversation


class SheetDialogueTests(unittest.TestCase):
    def test_screenshot_sequence_remembers_latest_day(self):
        with tempfile.TemporaryDirectory() as folder:
            ai_settings.save(folder, {'enabled': True, 'model': 'local'})
            model = Mock(side_effect=AssertionError('Must not need AI'))
            chat = Conversation(folder, model)
            registry = default_registry()
            for text in ('dán sheet ngày 14/12/2026', 'dán sheet ngày 13/12/2026', 'sheet ngày 13/12/2026'):
                reply = chat.route('user', text, registry)
                self.assertIn('VNDL hay VNDB', reply['message'])
            proposal = chat.route('user', 'kho L', registry)
            self.assertEqual(proposal['proposed_command'], 'sheet VNDL 13/12/2026')
            self.assertEqual(chat.route('user', 'ok', registry), 'sheet VNDL 13/12/2026')
            model.assert_not_called()

    def test_context_isolated_and_cancelled(self):
        with tempfile.TemporaryDirectory() as folder:
            ai_settings.save(folder, {'enabled': True, 'model': 'local'})
            chat = Conversation(folder, Mock(return_value={'command': '', 'question': 'Bạn cần ngày nào?'}))
            registry = default_registry()
            chat.route('a', 'dán sheet ngày 13/12/2026', registry)
            self.assertEqual(chat.route('b', 'kho L', registry)['code'], 'ai_chat')
            chat.route('a', 'hủy', registry)
            self.assertEqual(chat.route('a', 'kho L', registry)['code'], 'ai_chat')
