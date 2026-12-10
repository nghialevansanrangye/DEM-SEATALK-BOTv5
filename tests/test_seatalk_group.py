"""Group notifications target exactly the configured opaque group ID."""

import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot import seatalk
from test_seatalk import APP_ID, BASE, EMAIL, EMPLOYEE, SECRET, TOKEN, Opener, response

GROUP = "MDgxODczMDA3OTMy"


class SeaTalkGroupTests(unittest.TestCase):
    def token(self):
        return response({"code": 0, "app_access_token": TOKEN, "expire": 9999999999})

    def client(self, replies):
        opener = Opener(replies)
        return seatalk.Client(APP_ID, SECRET, opener=opener), opener

    def assert_safe(self, error):
        for value in (SECRET, TOKEN, "raw-private-response"):
            self.assertNotIn(value, str(error))

    def test_group_message_uses_exact_opaque_id_without_employee_lookup(self):
        client, opener = self.client([self.token(), response({"code": 0, "message_id": "group-1"})])
        result = client.send_group_text(GROUP, "DEM kiểm tra nhóm")
        self.assertEqual(result["message_id"], "group-1")
        self.assertEqual(
            [call.full_url for call in opener.calls],
            [BASE + "/auth/app_access_token", BASE + "/messaging/v2/group_chat"],
        )
        request = opener.calls[1]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
        self.assertEqual(
            json.loads(request.data),
            {
                "group_id": GROUP,
                "message": {"tag": "text", "text": {"content": "DEM kiểm tra nhóm"}},
            },
        )
        self.assertNotIn("employee_code", json.loads(request.data))
        self.assertNotIn("emails", json.loads(request.data))

    def test_base64_punctuation_is_preserved_instead_of_decoded(self):
        group = "opaque_group+value/with=padding=="
        client, opener = self.client([self.token(), response({"code": 0})])
        client.send_group_text(group, "test")
        self.assertEqual(json.loads(opener.calls[-1].data)["group_id"], group)

    def test_thread_routing_is_nested_in_message_not_request_root(self):
        client, opener = self.client([self.token(), response({"code": 0})])
        client.send_group_text(GROUP, "check gap", thread_id="root-message-1")
        payload = json.loads(opener.calls[-1].data)
        self.assertEqual(
            payload,
            {
                "group_id": GROUP,
                "message": {
                    "tag": "text",
                    "text": {"content": "check gap"},
                    "thread_id": "root-message-1",
                },
            },
        )

    def test_invalid_group_or_message_never_authenticates_or_sends(self):
        cases = [
            ("", "test"),
            (123, "test"),
            ("wrong id", "test"),
            ("wrong\nvalue", "test"),
            ("x" * 513, "test"),
            (GROUP, ""),
            (GROUP, "ắ" * 1000),
        ]
        for group, text in cases:
            with self.subTest(group=group, text_size=len(text)):
                client, opener = self.client([])
                with self.assertRaises(seatalk.SeaTalkError) as caught:
                    client.send_group_text(group, text)
                self.assert_safe(caught.exception)
                self.assertEqual(opener.calls, [])

    def test_group_auth_failure_does_not_attempt_message(self):
        client, opener = self.client(
            [response({"code": 1001, "message": "raw-private-response " + SECRET})]
        )
        with self.assertRaises(seatalk.SeaTalkError) as caught:
            client.send_group_text(GROUP, "test")
        self.assert_safe(caught.exception)
        self.assertFalse(caught.exception.delivery_unknown)
        self.assertEqual(len(opener.calls), 1)

    def test_group_http_service_and_timeout_failures_do_not_retry_or_send_privately(self):
        cases = [
            (
                HTTPError(
                    BASE + "/messaging/v2/group_chat",
                    403,
                    "raw-private-response",
                    {},
                    io.BytesIO(SECRET.encode()),
                ),
                True,
            ),
            (response({"code": 2001, "message": "raw-private-response " + TOKEN}), False),
            (TimeoutError("raw-private-response " + SECRET), True),
        ]
        for error, unknown in cases:
            with self.subTest(kind=type(error).__name__):
                client, opener = self.client([self.token(), error])
                with self.assertRaises(seatalk.SeaTalkError) as caught:
                    client.send_group_text(GROUP, "test")
                self.assert_safe(caught.exception)
                self.assertEqual(caught.exception.delivery_unknown, unknown)
                self.assertEqual(len(opener.calls), 2)
                self.assertEqual(opener.calls[-1].full_url, BASE + "/messaging/v2/group_chat")
                self.assertFalse(
                    any(
                        "single_chat" in call.full_url or "contacts" in call.full_url
                        for call in opener.calls
                    )
                )


class SeaTalkGroupConfigTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.path = self.directory / "seatalk.json"

    def save(self, **updates):
        config = {"enabled": True, "mode": "group", "app_id": APP_ID, "group_id": GROUP}
        config.update(updates)
        self.path.write_text(json.dumps(config), encoding="utf-8")
        return config

    def test_enabled_group_dispatches_once_to_group_only(self):
        self.save()
        with (
            patch.object(seatalk, "read_secret", return_value=SECRET) as secret,
            patch.object(seatalk, "Client") as client,
        ):
            self.assertTrue(seatalk.send_notification(self.directory, "DEM report", "VNDB summary"))
        secret.assert_called_once_with(APP_ID)
        client.assert_called_once_with(APP_ID, SECRET)
        group = client.return_value.send_group_text
        group.assert_called_once()
        self.assertEqual(group.call_args.args[0], GROUP)
        self.assertIn("DEM report", group.call_args.args[1])
        self.assertLessEqual(
            len(group.call_args.args[1].encode("utf-8")), seatalk.MAX_MESSAGE_BYTES
        )
        client.return_value.send_text.assert_not_called()
        client.return_value.lookup_employee.assert_not_called()

    def test_legacy_single_config_keeps_private_target(self):
        self.path.write_text(
            json.dumps(
                {
                    "enabled": True,
                    "app_id": APP_ID,
                    "employee_code": EMPLOYEE,
                    "recipient_email": EMAIL,
                }
            )
        )
        with (
            patch.object(seatalk, "read_secret", return_value=SECRET),
            patch.object(seatalk, "Client") as client,
        ):
            self.assertTrue(seatalk.send_notification(self.directory, "DEM", "text"))
        client.return_value.send_text.assert_called_once()
        self.assertEqual(client.return_value.send_text.call_args.args[0], EMPLOYEE)
        client.return_value.send_group_text.assert_not_called()

    def test_invalid_mixed_or_unknown_destination_fails_without_network(self):
        cases = [
            {"group_id": ""},
            {"group_id": "wrong\nvalue"},
            {"mode": "unknown"},
            {"employee_code": EMPLOYEE},
            {"mode": "single", "employee_code": EMPLOYEE, "group_id": GROUP},
            {"mode": "single", "employee_code": "", "group_id": GROUP},
        ]
        for updates in cases:
            with self.subTest(updates=updates):
                self.save(**updates)
                with (
                    patch.object(seatalk, "read_secret") as secret,
                    patch.object(seatalk, "Client") as client,
                ):
                    with self.assertRaises(seatalk.SeaTalkError) as caught:
                        seatalk.send_notification(self.directory, "subject", "text")
                    self.assertNotIn(SECRET, str(caught.exception))
                secret.assert_not_called()
                client.assert_not_called()

    def test_group_send_error_has_no_private_fallback(self):
        self.save()
        with (
            patch.object(seatalk, "read_secret", return_value=SECRET),
            patch.object(seatalk, "Client") as client,
        ):
            client.return_value.send_group_text.side_effect = seatalk.SeaTalkError(
                "SeaTalk chưa xác nhận", delivery_unknown=True
            )
            with self.assertRaises(seatalk.SeaTalkError) as caught:
                seatalk.send_notification(self.directory, "subject", "text")
        self.assertTrue(caught.exception.delivery_unknown)
        client.return_value.send_group_text.assert_called_once()
        client.return_value.send_text.assert_not_called()
        client.return_value.lookup_employee.assert_not_called()

    def test_disabled_group_does_not_read_secret_or_send(self):
        self.save(enabled=False)
        with (
            patch.object(seatalk, "read_secret") as secret,
            patch.object(seatalk, "Client") as client,
        ):
            self.assertFalse(seatalk.send_notification(self.directory, "subject", "text"))
        secret.assert_not_called()
        client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
