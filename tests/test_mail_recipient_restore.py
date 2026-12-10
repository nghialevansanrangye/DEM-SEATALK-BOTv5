"""Restored recipients remain stable while replies still target the newest mail."""

import base64
import unittest
from email import policy
from email.parser import BytesParser

from dem_bot import mail_report as mail
from tests import test_mail_reply_latest as fixtures


class RestoredRecipientTests(unittest.TestCase):
    send = fixtures.ReplyLatestMailTests.send

    def setUp(self):
        fixtures.ReplyLatestMailTests.setUp(self)
        self.config["restored_reply_recipients"] = {
            "restored-thread": {
                "sender": "owner@example.com",
                "to": ["lead@example.com"],
                "cc": [f"person{n}@example.com" for n in range(15)],
            }
        }

    def test_restores_full_list_but_replies_to_latest_message(self):
        self.config["excluded_recipients"] = ["person14@example.com"]
        session = fixtures.FakeGmailSession(
            {None: {"threads": [{"id": "restored-thread"}]}},
            {
                "restored-thread": {
                    "id": "restored-thread",
                    "messages": [
                        fixtures.gmail_message(
                            "restored-thread",
                            "<latest@example.com>",
                            900,
                            "Re: Team FD tháng 11.2026",
                            **{"From": "owner@example.com", "To": "", "Cc": "person0@example.com"},
                        )
                    ],
                }
            },
        )
        self.send(session)
        request = session.posts[0][1]["json"]
        message = BytesParser(policy=policy.default).parsebytes(
            base64.urlsafe_b64decode(request["raw"])
        )
        self.assertEqual(str(message["To"]), "lead@example.com")
        self.assertEqual(len(message["Cc"].addresses), 14)
        self.assertNotIn("person14@example.com", str(message["Cc"]))
        self.assertEqual(message["In-Reply-To"], "<latest@example.com>")
        self.assertEqual(request["threadId"], "restored-thread")

    def test_unrelated_thread_and_account_keep_original_recipients(self):
        headers = {"to": "unrelated@example.com"}
        self.assertEqual(
            mail._recipient_headers(self.config, {"thread_id": "other-thread", "headers": headers}),
            headers,
        )
        self.config["sender"] = "another@example.com"
        self.assertEqual(
            mail._recipient_headers(
                self.config, {"thread_id": "restored-thread", "headers": headers}
            ),
            headers,
        )

    def test_invalid_restored_address_is_rejected(self):
        entry = self.config["restored_reply_recipients"]["restored-thread"]
        entry["cc"] = ["bad\r\nBcc: intruder@example.com"]
        with self.assertRaises(mail.MailReportError):
            mail._recipient_headers(self.config, {"thread_id": "restored-thread"})
