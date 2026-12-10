"""Offline regressions for replying to the newest mail under the WH label."""

from contextlib import closing
import base64
from datetime import date, datetime
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from dem_bot import mail_report


def gmail_message(thread_id, message_id, timestamp, subject, labels=None, **headers):
    values = {
        "Subject": subject,
        "Message-ID": message_id,
        "From": "author@example.com",
        "To": "owner@example.com, team@example.com",
        **headers,
    }
    return {
        "id": "message-" + str(timestamp),
        "threadId": thread_id,
        "internalDate": str(timestamp),
        "labelIds": labels or [],
        "payload": {"headers": [{"name": name, "value": value} for name, value in values.items()]},
    }


class Response:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class FakeGmailSession:
    """Strict fake: any unplanned request, including a post-send GET, fails."""

    def __init__(self, pages, threads, labels=None):
        self.pages = pages
        self.threads = threads
        self.labels = [{"id": "Label_WH", "name": "WH"}] if labels is None else labels
        self.gets = []
        self.posts = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def get(self, url, **kwargs):
        if self.posts:
            raise AssertionError("No Gmail GET is needed after accepting the send")
        self.gets.append((url, kwargs))
        if url == "https://openidconnect.googleapis.com/v1/userinfo":
            return Response({"email": "owner@example.com"})
        endpoint = url.removeprefix("https://gmail.googleapis.com/gmail/v1/users/me/")
        if endpoint == "labels":
            return Response({"labels": self.labels})
        if endpoint == "threads":
            return Response(self.pages[kwargs["params"].get("pageToken")])
        if endpoint.startswith("threads/"):
            return Response(self.threads[endpoint.split("/", 1)[1]])
        raise AssertionError("Unexpected request: " + url)

    def post(self, url, **kwargs):
        if url.endswith("/modify"):
            return Response({"id": "modified-thread"})
        if url != "https://gmail.googleapis.com/gmail/v1/users/me/messages/send":
            raise AssertionError("Unexpected send endpoint")
        self.posts.append((url, kwargs))
        return Response({"id": "gmail-sent-1", "threadId": kwargs["json"]["threadId"]})


class ReplyLatestMailTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "gmail-token.json").write_text("{}", encoding="utf-8")
        self.report = self.root / "BBBG -WH ngày 11-11-2026.xlsx"
        self.report.write_bytes(b"synthetic Excel attachment")
        self.config = {
            "sender": "owner@example.com",
            "recipients": ["configured@example.com", "TEAM@example.com"],
            "gmail_label": "WH",
        }

    def send(self, session):
        with patch.object(mail_report, "_authorized_session", return_value=session):
            return mail_report._send_gmail(
                self.root,
                self.config,
                self.report,
                "Generated subject 11/2026 must not replace the actual subject",
                date(2026, 11, 11),
                42,
                {"thread_id": "stale-cached-thread"},
            )

    def test_reply_all_uses_global_newest_paginated_message_and_original_subject(self):
        dotted_subject = "Re: Team FD gửi xác nhận tháng 11.2026"
        session = FakeGmailSession(
            {
                None: {
                    "threads": [{"id": "middle"}, {"id": "oldest"}],
                    "nextPageToken": "page-2",
                },
                "page-2": {"threads": [{"id": "newest"}]},
            },
            {
                "oldest": {
                    "id": "oldest",
                    "messages": [gmail_message("oldest", "<old@example.com>", 100, "Old")],
                },
                "middle": {
                    "id": "middle",
                    "messages": [gmail_message("middle", "<middle@example.com>", 200, "Middle")],
                },
                "newest": {
                    "id": "newest",
                    # Unordered messages: choosing the last item would reply incorrectly.
                    "messages": [
                        gmail_message(
                            "newest",
                            "<latest@example.com>",
                            400,
                            dotted_subject,
                            **{
                                "Reply-To": "Reply desk <reply@example.com>",
                                "From": "Do not reply <noreply@example.com>",
                                "To": "OWNER@example.com, Team <team@example.com>",
                                "Cc": "TEAM@example.com, Cc <cc@example.com>, owner@example.com",
                                "References": "<root@example.com>",
                            },
                        ),
                        gmail_message("newest", "<earlier@example.com>", 300, "Earlier"),
                    ],
                },
            },
        )
        result = self.send(session)

        self.assertEqual(len(session.posts), 1)
        request = session.posts[0][1]
        self.assertEqual(request["json"]["threadId"], "newest")
        self.assertEqual(request["params"], {"fields": "id,threadId"})
        raw = request["json"]["raw"]
        message = BytesParser(policy=policy.default).parsebytes(
            base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        )
        self.assertEqual(str(message["Subject"]), dotted_subject)
        self.assertEqual(message["In-Reply-To"], "<latest@example.com>")
        self.assertEqual(message["References"], "<root@example.com> <latest@example.com>")
        self.assertEqual(
            [address for _name, address in getaddresses(message.get_all("To", []))],
            ["reply@example.com", "team@example.com"],
        )
        self.assertEqual(
            [address for _name, address in getaddresses(message.get_all("Cc", []))],
            ["cc@example.com"],
        )
        self.assertNotIn("noreply@example.com", str(message["To"]))
        self.assertIn("42", message.get_body(preferencelist=("plain",)).get_content())
        attachments = list(message.iter_attachments())
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_filename(), self.report.name)
        self.assertEqual(attachments[0].get_payload(decode=True), self.report.read_bytes())
        self.assertEqual(result["message_id"], message["Message-ID"])
        self.assertEqual(result["subject"], dotted_subject)
        self.assertTrue(result["reply_all"])
        self.assertEqual(result["thread_id"], "newest")
        self.assertTrue(
            any(
                call[1]["params"].get("pageToken") == "page-2"
                for call in session.gets
                if "params" in call[1]
            )
        )

    def test_draft_trash_and_spam_are_not_reply_targets(self):
        session = FakeGmailSession(
            {None: {"threads": [{"id": "valid"}, {"id": "draft-only"}]}},
            {
                "valid": {
                    "id": "valid",
                    "messages": [
                        gmail_message("valid", "<valid@example.com>", 10, "Valid tháng 11.2026"),
                        gmail_message("valid", "", 50, "Draft", labels=["DRAFT"]),
                        gmail_message("valid", "", 60, "Trash", labels=["TRASH"]),
                        gmail_message("valid", "", 70, "Spam", labels=["SPAM"]),
                    ],
                },
                "draft-only": {
                    "id": "draft-only",
                    "messages": [gmail_message("draft-only", "", 99, "Draft", labels=["DRAFT"])],
                },
            },
        )
        result = self.send(session)
        self.assertEqual(result["thread_id"], "valid")
        self.assertEqual(result["subject"], "Valid tháng 11.2026")

    def test_failed_label_creation_never_sends_a_message(self):
        cases = [
            FakeGmailSession({None: {"threads": []}}, {}, labels=[]),
        ]
        for session in cases:
            with self.subTest(labels=session.labels):
                with self.assertRaises(mail_report.MailReportError):
                    self.send(session)
                self.assertEqual(session.posts, [])

    def test_preflight_failure_preserves_old_uncertainty_and_allows_same_report_retry(self):
        db = self.root / "bot.sqlite3"
        old_timestamp = datetime(2026, 11, 10, 12).timestamp()
        with closing(sqlite3.connect(db)) as cx, cx:
            mail_report._initialize(cx)
            cx.execute(
                """INSERT INTO email_month_threads
                   (sender,month,thread_id,message_id,references_header,state,updated_at)
                   VALUES('owner@example.com', '2026-11', '', '', '', 'uncertain', ?)""",
                (old_timestamp,),
            )
            previous = mail_report._reserve_month_thread(
                cx, "owner@example.com", "2026-11", date(2026, 11, 11)
            )
        session = FakeGmailSession({None: {"threads": "invalid-metadata"}}, {})
        with self.assertRaises(mail_report.MailReportError):
            self.send(session)
        self.assertEqual(session.posts, [])
        mail_report._fail_month_thread(db, "owner@example.com", "2026-11", previous, False)
        with closing(sqlite3.connect(db)) as cx, cx:
            self.assertEqual(
                cx.execute("SELECT state,updated_at FROM email_month_threads").fetchone(),
                ("uncertain", old_timestamp),
            )
            # The new Nov 11 report was never posted and is still safe to retry.
            mail_report._reserve_month_thread(
                cx, "owner@example.com", "2026-11", date(2026, 11, 11)
            )


class StaleUncertainMailTests(unittest.TestCase):
    def setUp(self):
        self.cx = sqlite3.connect(":memory:")
        self.addCleanup(self.cx.close)
        mail_report._initialize(self.cx)
        self.old_timestamp = datetime(2026, 11, 10, 12).timestamp()

    def insert_state(self, state, sender="owner@example.com"):
        self.cx.execute(
            """INSERT INTO email_month_threads
               (sender,month,thread_id,message_id,references_header,state,updated_at)
               VALUES(?, '2026-11', '', '', '', ?, ?)""",
            (sender, state, self.old_timestamp),
        )

    def test_previous_day_uncertain_without_ids_allows_distinct_new_daily_report(self):
        # Matches the archived failure: uncertain first send with no saved Gmail IDs.
        self.insert_state("uncertain")
        previous = mail_report._reserve_month_thread(
            self.cx, "owner@example.com", "2026-11", date(2026, 11, 11)
        )
        self.assertEqual(previous["previous_state"], "uncertain")
        self.assertEqual(previous["thread_id"], "")
        self.assertEqual(
            self.cx.execute("SELECT state FROM email_month_threads").fetchone()[0], "sending"
        )

    def test_same_day_uncertain_and_active_sending_remain_blocked(self):
        for state, report_date in (
            ("uncertain", date(2026, 11, 10)),
            ("sending", date(2026, 11, 11)),
        ):
            with self.subTest(state=state):
                self.cx.execute("DELETE FROM email_month_threads")
                self.insert_state(state)
                with self.assertRaisesRegex(mail_report.MailReportError, "Kiểm tra Gmail"):
                    mail_report._reserve_month_thread(
                        self.cx, "owner@example.com", "2026-11", report_date
                    )
                self.assertEqual(
                    self.cx.execute("SELECT state FROM email_month_threads").fetchone()[0], state
                )

    def test_legacy_previous_day_uncertain_is_adopted_by_current_sender(self):
        self.insert_state("uncertain", sender="")
        mail_report._reserve_month_thread(
            self.cx, "owner@example.com", "2026-11", date(2026, 11, 11)
        )
        self.assertEqual(
            self.cx.execute("SELECT sender,state FROM email_month_threads").fetchone(),
            ("owner@example.com", "sending"),
        )
