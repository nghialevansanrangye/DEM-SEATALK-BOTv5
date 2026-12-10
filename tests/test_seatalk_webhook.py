import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from dem_bot import seatalk


class WebhookTests(unittest.TestCase):
    def test_post_text_without_app_auth(self):
        opener = Mock()
        opener.open.return_value = io.BytesIO(b'{"code":0}')
        seatalk.send_webhook("https://openapi.seatalk.io/webhook/group/test", "hello", opener)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(json.loads(request.data), {"tag": "text", "text": {"content": "hello"}})
        self.assertIsNone(request.get_header("Authorization"))

    def test_destination_overrides_thread_without_changing_inbound_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {"enabled": True, "mode": "group", "app_id": "test", "group_id": "original"}
            path = Path(directory)
            original = json.dumps(config)
            (path / "seatalk.json").write_text(original)
            (path / "seatalk-notifications.json").write_text(
                json.dumps({"webhook_url": "https://openapi.seatalk.io/webhook/group/test"})
            )
            with (
                patch.object(seatalk, "send_webhook") as send,
                patch.object(seatalk, "Client") as client,
            ):
                self.assertTrue(
                    seatalk.send_notification(
                        directory, "Status", "Done", group_id="original", thread_id="thread"
                    )
                )
                send.assert_called_once_with(
                    "https://openapi.seatalk.io/webhook/group/test", "Status\nDone"
                )
                client.assert_not_called()
            self.assertEqual((path / "seatalk.json").read_text(), original)

    def test_failure_never_retried_and_secret_not_in_error(self):
        for body in (b'{"code":5}', b"not json", b'{"code":true}'):
            opener = Mock()
            opener.open.return_value = io.BytesIO(body)
            with self.assertRaises(seatalk.SeaTalkError) as error:
                seatalk.send_webhook(
                    "https://openapi.seatalk.io/webhook/group/secret", "hello", opener
                )
            self.assertNotIn("secret", str(error.exception))
            opener.open.assert_called_once()

    def test_reject_other_hosts(self):
        opener = Mock()
        with self.assertRaises(seatalk.SeaTalkError):
            seatalk.send_webhook("https://example.com/webhook/group/test", "hello", opener)
        opener.open.assert_not_called()
