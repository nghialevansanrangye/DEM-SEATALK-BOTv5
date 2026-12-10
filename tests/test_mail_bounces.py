import base64
import unittest
from unittest.mock import patch

from dem_bot import mail_report as m


def report(status="5.1.1", action="failed", diagnostic=""):
    return (
        "MIME-Version: 1.0\r\n"
        'Content-Type: multipart/report; report-type=delivery-status; boundary="dsn"\r\n\r\n'
        "--dsn\r\nContent-Type: text/plain\r\n\r\n"
        "Delivery failure. Keep good@example.com in the recipient list.\r\n"
        "--dsn\r\nContent-Type: message/delivery-status\r\n\r\n"
        "Reporting-MTA: dns; example.com\r\n\r\n"
        f"Final-Recipient: rfc822; BAD@example.com\r\nAction: {action}\r\nStatus: {status}\r\n"
        f"Diagnostic-Code: smtp; {diagnostic}\r\n\r\n"
        "Final-Recipient: rfc822; good@example.com\r\nAction: delivered\r\nStatus: 2.0.0\r\n\r\n"
        "--dsn--\r\n"
    ).encode()


class BounceTests(unittest.TestCase):
    def test_only_permanent_missing_addresses_are_removed(self):
        for status in ("5.1.1", "5.1.2"):
            self.assertEqual(m._nonexistent_recipients(report(status)), {"bad@example.com"})
        for status in ("4.1.1", "4.2.2", "5.2.1", "5.2.2", "5.7.1", "5.0.0"):
            self.assertEqual(m._nonexistent_recipients(report(status)), set())
        self.assertEqual(m._nonexistent_recipients(report(action="delayed")), set())
        self.assertEqual(
            m._nonexistent_recipients(b"Subject: fail\r\n\r\n5.1.1 bad@example.com"), set()
        )

    def test_gmail_inactive_account_is_excluded(self):
        self.assertEqual(
            m._nonexistent_recipients(
                report(
                    "5.2.1",
                    diagnostic="550-5.2.1 The email account that you tried to reach is inactive.",
                )
            ),
            {"bad@example.com"},
        )

    def test_reads_only_delivery_reports_and_deduplicates_ids(self):
        with patch.object(
            m,
            "_gmail_metadata_get",
            return_value={
                "raw": base64.urlsafe_b64encode(report()).decode().rstrip("="),
            },
        ) as get:
            self.assertEqual(
                m._failed_thread_recipients(
                    None,
                    {
                        "delivery_reports": ["bounce-id", "bounce-id"],
                    },
                ),
                {"bad@example.com"},
            )
        get.assert_called_once_with(
            None, "messages/bounce-id", {"format": "raw", "fields": "raw"}, "thông báo trả thư"
        )

    def test_no_delivery_report_needs_no_extra_request(self):
        with patch.object(m, "_gmail_metadata_get") as get:
            self.assertEqual(m._failed_thread_recipients(None, {}), set())
        get.assert_not_called()
