import json
import unittest
from unittest.mock import Mock

from dem_bot.public_dialogue_model import plan, compress


class DialogueModelTests(unittest.TestCase):
    def test_followup_keeps_original_and_history(self):
        history = [{'role': 'user', 'parts': [{'text': 'Thời tiết hôm nay'}]},
                   {'role': 'model', 'parts': [{'text': 'Ở đâu?'}]}]
        generate = Mock(return_value=json.dumps({'action': 'search', 'text': 'Thời tiết hôm nay Đà Nẵng'}))
        self.assertEqual(plan('Đà Nẵng', history, generate)['action'], 'search')
        sent = generate.call_args.args[0]['contents']
        self.assertEqual(sent[:-1], history)
        self.assertEqual(sent[-1]['parts'][0]['text'], 'Đà Nẵng')

    def test_topic_switch_is_not_rewritten_as_weather(self):
        generate = Mock(return_value=json.dumps({'action': 'answer', 'text': 'SUM cộng các số.'}))
        self.assertEqual(plan('Giải thích SUM', [], generate)['action'], 'answer')
        self.assertEqual(generate.call_args.args[0]['contents'][0]['parts'][0]['text'], 'Giải thích SUM')

    def test_invalid_plan_fails_closed(self):
        for raw in ('{}', '{"action":"execute","text":"send"}', 'not json'):
            with self.assertRaises(ValueError):
                plan('Hello', [], Mock(return_value=raw))

    def test_compression_preserves_recent_turns_and_uses_old_context(self):
        history = [{'role': 'user' if i % 2 == 0 else 'model', 'parts': [{'text': str(i) + 'x' * 2000}]} for i in range(20)]
        generate = Mock(return_value='Người dùng hỏi thời tiết Đà Nẵng, sau đó chuyển sang Excel.')
        compact = compress(history, generate)
        self.assertEqual(compact[-8:], history[-8:])
        self.assertEqual(len(compact), 10)
        self.assertIn(history[0]['parts'][0]['text'], generate.call_args.args[0]['contents'][0]['parts'][0]['text'])

    def test_short_history_needs_no_summary_request(self):
        generate = Mock()
        self.assertEqual(compress([], generate), [])
        generate.assert_not_called()
