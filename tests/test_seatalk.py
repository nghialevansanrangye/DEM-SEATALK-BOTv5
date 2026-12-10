"""SeaTalk personal notifications use bounded requests without exposing credentials."""

import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot import seatalk

APP_ID = "dem-test-app"
SECRET = "test-secret-never-log"
TOKEN = "test-token-never-log"
EMAIL = "levan.nghia01@shopee.com"
EMPLOYEE = "employee-test-001"
BASE = "https://openapi.seatalk.io"


def response(value):
    return io.BytesIO(json.dumps(value).encode("utf-8"))


class Opener:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def open(self, request, timeout):
        self.calls.append(request)
        reply = next(self.replies)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class SeaTalkTests(unittest.TestCase):
    def token(self):
        return response({"code": 0, "app_access_token": TOKEN, "expire": 9999999999})

    def assert_safe(self, error):
        for secret in (SECRET, TOKEN, "raw-private-response"):
            self.assertNotIn(secret, str(error))

    def client(self, replies):
        opener = Opener(replies)
        return seatalk.Client(APP_ID, SECRET, opener=opener), opener

    def test_personal_message_auth_payload_recipient_and_no_group_endpoint(self):
        client, opener = self.client([self.token(), response({"code": 0, "message_id": "msg-1"})])
        result = client.send_text(EMPLOYEE, "Kiểm tra DEM")
        self.assertIsInstance(result, dict)
        self.assertEqual(len(opener.calls), 2)
        auth, send = opener.calls
        self.assertEqual(auth.full_url, BASE + "/auth/app_access_token")
        self.assertEqual(auth.get_method(), "POST")
        self.assertEqual(json.loads(auth.data), {"app_id": APP_ID, "app_secret": SECRET})
        self.assertEqual(send.full_url, BASE + "/messaging/v2/single_chat")
        self.assertEqual(send.get_header("Authorization"), "Bearer " + TOKEN)
        self.assertEqual(
            json.loads(send.data),
            {
                "employee_code": EMPLOYEE,
                "message": {"tag": "text", "text": {"content": "Kiểm tra DEM"}},
            },
        )
        self.assertNotIn("group_id", json.loads(send.data))

    def test_employee_lookup_requires_exact_email_and_uses_contact_endpoint(self):
        client, opener = self.client(
            [
                self.token(),
                response({"code": 0, "employees": [{"email": EMAIL, "employee_code": EMPLOYEE}]}),
            ]
        )
        self.assertEqual(client.lookup_employee(EMAIL), EMPLOYEE)
        lookup = opener.calls[-1]
        self.assertEqual(lookup.full_url, BASE + "/contacts/v2/get_employee_code_with_email")
        self.assertEqual(json.loads(lookup.data), {"emails": [EMAIL]})
        self.assertEqual(lookup.get_header("Authorization"), "Bearer " + TOKEN)

    def test_legacy_employee_lookup_response_is_supported(self):
        client, _ = self.client(
            [
                self.token(),
                response(
                    {
                        "code": 0,
                        "results": [{"email": EMAIL, "exists": True, "employee_code": EMPLOYEE}],
                    }
                ),
            ]
        )
        self.assertEqual(client.lookup_employee(EMAIL), EMPLOYEE)

    def test_missing_mismatched_duplicate_or_empty_employee_code_never_selects_someone_else(self):
        for rows in (
            [],
            [{"email": "other@shopee.com", "employee_code": EMPLOYEE}],
            [
                {"email": EMAIL, "employee_code": EMPLOYEE},
                {"email": EMAIL, "employee_code": "someone-else"},
            ],
            [{"email": EMAIL, "employee_code": ""}],
        ):
            with self.subTest(rows=rows):
                client, opener = self.client(
                    [self.token(), response({"code": 0, "employees": rows})]
                )
                with self.assertRaises(seatalk.SeaTalkError) as caught:
                    client.lookup_employee(EMAIL)
                self.assert_safe(caught.exception)
                self.assertEqual(len(opener.calls), 2)
                self.assertFalse(any("single_chat" in call.full_url for call in opener.calls))

    def test_legacy_not_found_employee_does_not_become_a_recipient(self):
        client, _ = self.client(
            [
                self.token(),
                response(
                    {
                        "code": 0,
                        "results": [{"email": EMAIL, "exists": False, "employee_code": EMPLOYEE}],
                    }
                ),
            ]
        )
        with self.assertRaises(seatalk.SeaTalkError):
            client.lookup_employee(EMAIL)

    def test_auth_failure_never_attempts_message_or_exposes_response(self):
        client, opener = self.client(
            [response({"code": 1001, "message": "raw-private-response " + SECRET})]
        )
        with self.assertRaises(seatalk.SeaTalkError) as caught:
            client.send_text(EMPLOYEE, "test")
        self.assert_safe(caught.exception)
        self.assertFalse(caught.exception.delivery_unknown)
        self.assertEqual(len(opener.calls), 1)

    def test_missing_token_on_success_code_is_a_failure(self):
        client, opener = self.client([response({"code": 0})])
        with self.assertRaises(seatalk.SeaTalkError) as caught:
            client.send_text(EMPLOYEE, "test")
        self.assert_safe(caught.exception)
        self.assertEqual(len(opener.calls), 1)

    def test_http_error_on_send_is_safe_and_not_retried(self):
        error = HTTPError(
            BASE + "/messaging/v2/single_chat",
            403,
            "raw-private-response",
            {},
            io.BytesIO(SECRET.encode()),
        )
        client, opener = self.client([self.token(), error])
        with self.assertRaises(seatalk.SeaTalkError) as caught:
            client.send_text(EMPLOYEE, "test")
        self.assert_safe(caught.exception)
        self.assertEqual(len(opener.calls), 2)

    def test_service_error_on_send_is_not_accepted_as_delivery(self):
        client, opener = self.client(
            [self.token(), response({"code": 2001, "message": "raw-private-response " + TOKEN})]
        )
        with self.assertRaises(seatalk.SeaTalkError) as caught:
            client.send_text(EMPLOYEE, "test")
        self.assert_safe(caught.exception)
        self.assertEqual(len(opener.calls), 2)

    def test_timeout_after_message_request_reports_unknown_delivery_without_retry(self):
        client, opener = self.client([self.token(), TimeoutError("raw-private-response " + TOKEN)])
        with self.assertRaises(seatalk.SeaTalkError) as caught:
            client.send_text(EMPLOYEE, "test")
        self.assertTrue(caught.exception.delivery_unknown)
        self.assert_safe(caught.exception)
        self.assertEqual(len(opener.calls), 2)

    def test_invalid_or_oversized_response_is_safe(self):
        for body in (b"<html>raw-private-response</html>", b"x" * (256 * 1024 + 1)):
            with self.subTest(size=len(body)):
                client, opener = self.client([io.BytesIO(body)])
                with self.assertRaises(seatalk.SeaTalkError) as caught:
                    client.send_text(EMPLOYEE, "test")
                self.assert_safe(caught.exception)
                self.assertEqual(len(opener.calls), 1)

    def test_invalid_recipient_or_oversized_message_never_sends_request(self):
        for recipient, content in (("", "test"), (EMPLOYEE, ""), (EMPLOYEE, "ắ" * 1000)):
            with self.subTest(recipient=recipient, size=len(content)):
                client, opener = self.client([])
                with self.assertRaises(seatalk.SeaTalkError):
                    client.send_text(recipient, content)
                self.assertEqual(opener.calls, [])

    def test_default_client_disables_http_redirects(self):
        with patch.object(
            seatalk, "build_opener", return_value=Opener([self.token(), response({"code": 0})])
        ) as factory:
            client = seatalk.Client(APP_ID, SECRET)
            client.send_text(EMPLOYEE, "test")
        handlers = [
            handler
            for handler in factory.call_args.args
            if isinstance(handler, HTTPRedirectHandler)
        ]
        self.assertTrue(handlers)
        self.assertIsNone(
            handlers[0].redirect_request(None, None, 302, "redirect", {}, "https://other.example")
        )

    def test_notification_text_is_bounded_utf8_without_appending_notes(self):
        content = seatalk.notification_text("DEM đối chiếu VNDB", "Chênh lệch sản phẩm ắ\n" * 1000)
        self.assertLessEqual(len(content.encode("utf-8")), seatalk.MAX_MESSAGE_BYTES)
        self.assertEqual(content.encode("utf-8").decode("utf-8"), content)
        self.assertIn("DEM đối chiếu VNDB", content)
        self.assertNotIn("CSV xem trong app bot", content)
        self.assertEqual(seatalk.notification_text("Title", "Body"), "Title\nBody")


class SeaTalkConfigTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.path = self.directory / "seatalk.json"

    def config(self, **updates):
        value = {
            "enabled": True,
            "app_id": APP_ID,
            "employee_code": EMPLOYEE,
            "recipient_email": EMAIL,
        }
        value.update(updates)
        self.path.write_text(json.dumps(value), encoding="utf-8")

    def test_missing_and_disabled_config_do_not_use_network_or_secret_store(self):
        with (
            patch.object(seatalk, "read_secret") as secret,
            patch.object(seatalk, "Client") as client,
        ):
            self.assertIsNone(seatalk.load_config(self.directory))
            self.assertFalse(seatalk.send_notification(self.directory, "subject", "text"))
            self.config(enabled=False)
            self.assertIsNone(seatalk.load_config(self.directory))
            self.assertFalse(seatalk.send_notification(self.directory, "subject", "text"))
        secret.assert_not_called()
        client.assert_not_called()

    def test_valid_config_reads_secret_by_app_id_and_sends_to_one_employee(self):
        self.config()
        with (
            patch.object(seatalk, "read_secret", return_value=SECRET) as secret,
            patch.object(seatalk, "Client") as client,
        ):
            self.assertTrue(seatalk.send_notification(self.directory, "DEM test", "content"))
        secret.assert_called_once_with(APP_ID)
        client.assert_called_once_with(APP_ID, SECRET)
        args = client.return_value.send_text.call_args.args
        self.assertEqual(args[0], EMPLOYEE)
        self.assertEqual(args[1], "DEM test\ncontent")

    def test_invalid_config_fails_safely_instead_of_choosing_another_destination(self):
        for updates in (
            {"app_id": ""},
            {"employee_code": ""},
            {"app_id": "bad\nvalue"},
            {"mode": "group"},
        ):
            with self.subTest(updates=updates):
                self.config(**updates)
                with self.assertRaises(seatalk.SeaTalkError) as caught:
                    seatalk.load_config(self.directory)
                self.assertNotIn(SECRET, str(caught.exception))
        self.path.write_text("{invalid", encoding="utf-8")
        with self.assertRaises(seatalk.SeaTalkError):
            seatalk.load_config(self.directory)

    def test_missing_saved_secret_never_attempts_message(self):
        self.config()
        with (
            patch.object(
                seatalk, "read_secret", side_effect=seatalk.SeaTalkError("Chưa lưu App Secret")
            ),
            patch.object(seatalk, "Client") as client,
        ):
            with self.assertRaises(seatalk.SeaTalkError):
                seatalk.send_notification(self.directory, "subject", "text")
        client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
