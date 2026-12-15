import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import Mock
from dem_bot.commands import default_registry
from dem_bot.conversation_policy import capabilities, validate_operands
from dem_bot.conversation_view import preview
from dem_bot.natural_commands import natural_text
from dem_bot import ai_settings
from dem_bot.conversation import Conversation


class CapabilityTests(unittest.TestCase):
    def test_spx_confirmation_uses_prepared_report(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ai_settings.save(root, {'enabled': True, 'model': 'local'})
            (root / 'handover').mkdir()
            path = root / 'handover' / 'pending-test.json'
            path.write_text(json.dumps({'date': '14/12/2026'}))
            chat = Conversation(root, Mock())
            result = {'ok': True, 'command': 'handover.compare', 'message': 'Gõ: xác nhận gửi mail SPX'}
            chat.remember('actor', 'đối soát SPX', dict(result))
            self.assertEqual(chat.route('actor', 'ok', default_registry()), 'xác nhận gửi mail SPX')
            chat.remember('actor', 'đối soát SPX', dict(result))
            path.write_text(json.dumps({'date': '13/12/2026'}))
            self.assertFalse(chat.route('actor', 'ok', default_registry())['ok'])

    def test_qc_natural_proposal_requires_approval(self):
        with tempfile.TemporaryDirectory() as folder:
            ai_settings.save(folder, {'enabled': True, 'model': 'local'})
            model = Mock(return_value={'command': 'qc good SPXVN123 123_456 2', 'question': ''})
            chat = Conversation(folder, model)
            result = chat.route('actor', 'Khai báo good đơn SPXVN123 SKU 123_456 số lượng 2 giúp tôi', default_registry())
            self.assertEqual(result['code'], 'ai_review')
            self.assertEqual(chat.route('actor', 'ok', default_registry()), 'qc good SPXVN123 123_456 2')
    def test_entire_registry_has_conversation_policy(self):
        registry = default_registry()
        self.assertEqual(capabilities(registry) | {'email.confirm', 'handover.confirm'},
                         {c['id'] for c in registry.describe()})
        for spec in registry.describe():
            if spec['id'] not in capabilities(registry):
                continue
            for sample in spec['examples']:
                with self.subTest(command=sample):
                    request = registry.parse(sample)
                    validate_operands(request, natural_text(sample))
                    self.assertIn('ok', preview(sample, registry))

    def test_qc_preview_displays_all_operands(self):
        text = preview('qc good SPXVN123 123_456 2', default_registry())
        for value in ('spxvn123', '123_456', 'Số lượng: 2'):
            self.assertIn(value, text)

    def test_invented_identifier_rejected_even_when_numbers_exist(self):
        req = default_registry().parse('qc good SPXVN123 123_456 2')
        with self.assertRaises(ValueError):
            validate_operands(req, 'khai bao good don abc123 sku 123_456 so luong 2')

    def test_destructive_intent_required(self):
        with self.assertRaises(ValueError):
            validate_operands(default_registry().parse('qc xóa'), 'giup toi voi')
