import unittest
import tempfile
from unittest.mock import Mock

from dem_bot.public_conversation import PublicConversation


class PublicConversationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name

    def test_weather_followup_and_public_history(self):
        chat = PublicConversation()
        answer = Mock(side_effect=[
            {'ok': True, 'code': 'web_location_needed', 'message': 'Ở đâu?'},
            {'ok': True, 'message': 'Kết quả'},
        ])
        chat.ask(self.root, 'account', 'thời tiết hôm nay', True, answer)
        chat.ask(self.root, 'account', 'Đà Nẵng', True, answer)
        self.assertEqual(answer.call_args.args[1], 'Đà Nẵng')
        self.assertEqual(len(answer.call_args.kwargs['history']), 2)

    def test_clear_account_and_reopen(self):
        chat = PublicConversation()
        answer = Mock(return_value={'ok': True, 'message': 'Trả lời'})
        for _ in range(8):
            chat.ask(self.root, 'a', 'Xin chào', True, answer)
        self.assertEqual(len(answer.call_args.kwargs['history']), 14)
        chat = PublicConversation()
        chat.ask(self.root, 'a', 'Tiếp tục', True, answer)
        self.assertEqual(len(answer.call_args.kwargs['history']), 16)
        chat.ask(self.root, 'b', 'Xin chào', True, answer)
        self.assertEqual(answer.call_args.kwargs['history'], [])
        chat.clear()
        chat.ask(self.root, 'b', 'Xin chào', True, answer)
        self.assertEqual(answer.call_args.kwargs['history'], [])
        chat.ask(self.root, 'a', 'Tiếp tục', True, answer)
        self.assertEqual(len(answer.call_args.kwargs['history']), 18)

    def test_failure_not_remembered_and_clear_during_request(self):
        chat = PublicConversation()
        fail = Mock(return_value={'ok': False, 'message': 'Blocked'})
        chat.ask(self.root, 'a', 'private', True, fail)
        self.assertEqual(chat._history, [])
        def clear(*args, **kwargs):
            chat.clear()
            return {'ok': True, 'message': 'Old result'}
        self.assertFalse(chat.ask(self.root, 'a', 'Hi', True, clear)['ok'])
        self.assertEqual(chat._history, [])

    def test_without_consent_never_calls_provider(self):
        answer = Mock()
        self.assertFalse(PublicConversation().ask('.', 'a', 'Hi', False, answer)['ok'])
        answer.assert_not_called()
