import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from dem_bot import gemini_public as gemini


class GeminiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vault = Mock()
        self.vault.get_password.return_value = 'test-key-12345678901234567890'
        self.patch = patch.object(gemini, '_vault', return_value=self.vault)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        gemini._write(self.root, {'enabled': True, 'model': 'gemini-test'})

    def test_consent_and_private_data_never_call_network(self):
        with patch.object(gemini, 'build_opener') as network:
            self.assertFalse(gemini.ask(self.root, 'Hello')['ok'])
            for text in ('SPXVN123', 'SKU 123_456', 'VNDL', 'secret@example.com', 'nội bộ'):
                self.assertFalse(gemini.ask(self.root, text, True)['ok'])
            network.assert_not_called()

    def test_stateless_request_and_plain_answer(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = json.dumps({'candidates':[{'finishReason':'STOP', 'content':{'parts':[{'text':json.dumps({'action':'answer','text':'Answer'})}]}}]}).encode()
        opener = Mock()
        opener.open.return_value = response
        with patch.object(gemini, 'build_opener', return_value=opener):
            result = gemini.ask(self.root, 'Explain SUM', True)
        self.assertTrue(result['ok'])
        request = opener.open.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(payload['contents'], [{'role':'user','parts':[{'text':'Explain SUM'}]}])
        self.assertNotIn('tools', payload)
        self.assertNotIn('test-key', request.full_url)
        self.assertNotIn('command', result)

    def test_contextual_search_uses_resolved_query_and_cites_sources(self):
        def response(text):
            r = Mock()
            r.__enter__ = Mock(return_value=r)
            r.__exit__ = Mock(return_value=False)
            r.read.return_value = json.dumps({'candidates': [{'finishReason': 'STOP',
                'content': {'parts': [{'text': text}]}}]}).encode()
            return r
        opener = Mock()
        opener.open.side_effect = [
            response(json.dumps({'action': 'search', 'text': 'Weather Da Nang tomorrow'})),
            response('Weather details [1]'),
        ]
        history = [{'role': 'user', 'parts': [{'text': 'Weather Da Nang today'}]},
                   {'role': 'model', 'parts': [{'text': 'Today details'}]}]
        web = {'context': 'public snippets', 'sources': [{'title': 'Forecast', 'url': 'https://example.com/weather'}]}
        with patch.object(gemini, 'build_opener', return_value=opener), patch('dem_bot.public_web_context.prepare', return_value=web) as search:
            result = gemini.ask(self.root, 'And tomorrow?', True, history=history)
        self.assertTrue(result['ok'])
        search.assert_called_once_with('Weather Da Nang tomorrow', force_search=True)
        self.assertIn('https://example.com/weather', result['message'])
        self.assertEqual(json.loads(opener.open.call_args.args[0].data)['contents'][:-1], history)

    def test_model_generated_private_search_is_blocked(self):
        with patch('dem_bot.public_dialogue_model.plan', return_value={'action': 'search', 'text': 'SPXVN123456'}), patch('dem_bot.public_web_context.prepare') as search:
            result = gemini.ask(self.root, 'Search please', True)
        self.assertFalse(result['ok'])
        search.assert_not_called()

    def test_key_never_written_or_returned(self):
        key = 'private-key-123456789012345'
        result = gemini.settings(self.root, 'save', {'enabled':True,'model':'gemini-test','key':key})
        self.assertTrue(result['ok'])
        self.assertNotIn(key, (self.root/'gemini-public.json').read_text())
        self.assertNotIn(key, str(gemini.settings(self.root)))
        self.vault.set_password.assert_called_once()

    def test_authorization_key_with_dot_is_saved_only_in_vault(self):
        key = 'AQ.synthetic-test-key-1234567890'
        result = gemini.settings(self.root, 'save', {
            'enabled': True, 'model': 'gemini-test', 'key': key,
        })
        self.assertTrue(result['ok'])
        self.assertEqual(self.vault.set_password.call_args.args[2], key)
        self.assertNotIn(key, (self.root / 'gemini-public.json').read_text())
        self.assertNotIn(key, str(result))

    def test_invalid_key_reports_format_without_exposing_secret(self):
        for key in ('AQ.synthetic-key-1234567890\r\nHeader: value', 'has spaces 123456789012345', 123):
            with self.subTest(key_type=type(key).__name__):
                result = gemini.settings(self.root, 'save', {
                    'enabled': True, 'model': 'gemini-test', 'key': key,
                })
                self.assertFalse(result['ok'])
                self.assertIn('Định dạng API key', result['message'])
        self.vault.set_password.assert_not_called()

    def test_disabled_and_quota_do_not_fallback(self):
        opener = Mock()
        opener.open.side_effect = HTTPError('https://example.com',429,'secret',{},None)
        with patch.object(gemini, 'build_opener', return_value=opener):
            result = gemini.ask(self.root, 'Hello', True)
        self.assertFalse(result['ok'])
        self.assertNotIn('secret', result['message'])
        self.assertEqual(opener.open.call_count, 1)
        gemini.settings(self.root, 'delete')
        self.assertFalse(gemini._config(self.root)['enabled'])

    def test_redirect_and_invalid_model_rejected(self):
        self.assertIsNone(gemini._NoRedirect().redirect_request(None,None,302,'',{},'https://example.com'))
        self.assertFalse(gemini.settings(self.root,'save',{'enabled':True,'model':'../bad','key':''})['ok'])
