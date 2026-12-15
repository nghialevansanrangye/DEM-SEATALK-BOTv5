import json
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

from dem_bot.command_ai import interpret
from dem_bot.commands import CommandError
from dem_bot.local_ai import complete


class LocalAITests(unittest.TestCase):
    def response(self, body):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(body).encode()
        return response

    @patch("dem_bot.local_ai.build_opener")
    def test_local_transport_checks_model_and_sends_no_key(self, factory):
        factory.return_value.open.side_effect = [
            self.response({"model_info": {"general.architecture": "qwen2"}}),
            self.response({"done": True}),
            self.response({"done": True, "done_reason": "stop", "message": {
                "content": json.dumps({"command": "gửi mail", "question": ""})}}),
        ]
        answer = complete("test:small", [{"role": "user", "content": "hello"}], {})
        self.assertEqual(answer["command"], "gửi mail")
        calls = factory.return_value.open.call_args_list
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[2].args[0].full_url, "http://127.0.0.1:11434/api/chat")
        self.assertNotIn("Authorization", calls[2].args[0].headers)
        self.assertNotIn("hello", calls[0].args[0].data.decode())
        warm = calls[1]
        self.assertTrue(warm.args[0].full_url.endswith("/generate"))
        self.assertNotIn("hello", warm.args[0].data.decode())
        self.assertEqual(warm.kwargs["timeout"], 120)
        self.assertEqual(calls[2].kwargs["timeout"], 90)
        self.assertEqual(json.loads(warm.args[0].data)["options"]["num_ctx"], 8192)

    @patch("dem_bot.local_ai.build_opener")
    def test_failed_warmup_does_not_send_chat_and_next_call_recovers(self, factory):
        info = {"model_info": {"architecture": "local"}}
        factory.return_value.open.side_effect = [self.response(info), TimeoutError()]
        with self.assertRaises(TimeoutError):
            complete("local", [{"role": "user", "content": "private"}], {})
        self.assertEqual(factory.return_value.open.call_count, 2)
        factory.return_value.open.side_effect = [
            self.response(info), self.response({"done": True}),
            self.response({"done": True, "done_reason": "stop", "message": {
                "content": '{"command":"","question":"OK"}'}}),
        ]
        self.assertEqual(complete("local", [], {})["question"], "OK")

    @patch("dem_bot.local_ai.build_opener")
    def test_unready_model_never_receives_user_text(self, factory):
        factory.return_value.open.side_effect = [
            self.response({"model_info": {"architecture": "local"}}),
            self.response({"done": False}),
        ]
        with self.assertRaises(ValueError):
            complete("local", [], {})
        self.assertEqual(factory.return_value.open.call_count, 2)

    @patch("dem_bot.local_ai.build_opener")
    def test_remote_model_rejected_before_user_text(self, factory):
        factory.return_value.open.return_value = self.response({"remote_host": "example.com"})
        with self.assertRaises(ValueError):
            complete("alias", [], {})
        self.assertEqual(factory.return_value.open.call_count, 1)

    @patch("dem_bot.local_ai.build_opener")
    def test_incomplete_or_invalid_answers_are_rejected(self, factory):
        for result in (
            {"done": False},
            {"done": True, "done_reason": "length"},
            {"done": True, "done_reason": "stop", "message": {"content": "not json"}},
            {"done": True, "done_reason": "stop", "message": {"content": '{"command":12,"question":""}'}},
        ):
            with self.subTest(result=result):
                factory.return_value.open.side_effect = [
                    self.response({"model_info": {"general.architecture": "qwen2"}}),
                    self.response({"done": True}),
                    self.response(result),
                ]
                with self.assertRaises(ValueError):
                    complete("local", [], {})

    @patch("dem_bot.local_ai.build_opener")
    def test_cloud_name_never_connects(self, factory):
        with self.assertRaises(ValueError):
            complete("model:cloud", [], {})
        factory.assert_not_called()

    @patch("dem_bot.local_ai.build_opener")
    def test_size_limit_and_proxy_redirect_controls(self, factory):
        response = self.response({})
        response.__enter__.return_value.read.return_value = b"x" * 65537
        factory.return_value.open.return_value = response
        with self.assertRaises(ValueError):
            complete("local", [], {})
        proxy, redirects = factory.call_args.args
        self.assertEqual(proxy.proxies, {})
        self.assertIsNone(redirects.redirect_request(None, None, 302, "", {}, "https://example.com"))

    @patch("dem_bot.local_ai.build_opener")
    def test_thinking_is_disabled_for_supported_models(self, factory):
        factory.return_value.open.side_effect = [
            self.response({"model_info": {"x": 1}, "capabilities": ["thinking"]}),
            self.response({"done": True}),
            self.response({"done": True, "done_reason": "stop", "message": {
                "content": '{"command":"","question":"OK"}'}}),
        ]
        complete("local", [], {})
        payload = json.loads(factory.return_value.open.call_args.args[0].data)
        self.assertIs(payload["think"], False)

    @patch.dict("os.environ", {"DEM_COMMAND_AI_ENABLED": "1",
                "DEM_COMMAND_AI_PROVIDER": "ollama", "DEM_COMMAND_AI_MODEL": "local"}, clear=True)
    @patch("dem_bot.local_ai.complete")
    def test_local_provider_needs_no_key_and_never_falls_back(self, local):
        local.return_value = {"command": "", "question": "missing"}
        self.assertEqual(interpret("hello", [], date.today()), local.return_value)
        local.side_effect = TimeoutError("private input")
        with self.assertRaises(CommandError) as caught:
            interpret("hello", [], date.today())
        self.assertEqual(caught.exception.code, "ai_unavailable")
        self.assertNotIn("private input", str(caught.exception))

    @patch.dict("os.environ", {}, clear=True)
    @patch("dem_bot.local_ai.complete")
    def test_disabled_makes_no_request(self, local):
        self.assertIsNone(interpret("hello", [], date.today()))
        local.assert_not_called()
