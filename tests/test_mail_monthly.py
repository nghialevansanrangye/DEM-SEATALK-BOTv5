"""Offline checks for keeping monthly report conversations under one WH label."""

from contextlib import closing
import base64
from datetime import date
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from dem_bot import mail_report

SUBJECT_PREFIX = "Team FD gửi xác nhận danh sách đơn hàng Cancel after checking từ OB tháng "


def month_thread(thread_id, timestamp, subject):
    return {
        "id": thread_id,
        "messages": [
            {
                "id": "message-" + thread_id,
                "threadId": thread_id,
                "internalDate": str(timestamp),
                "labelIds": [],
                "payload": {
                    "headers": [
                        {"name": "Subject", "value": subject},
                        {"name": "Message-ID", "value": "<" + thread_id + "@example.com>"},
                        {"name": "From", "value": "author@example.com"},
                        {"name": "To", "value": "owner@example.com, team@example.com"},
                        {"name": "Cc", "value": "cc@example.com"},
                    ]
                },
            }
        ],
    }


class HttpError(RuntimeError):
    def __init__(self, response):
        super().__init__("Synthetic Google HTTP error")
        self.response = response


class Response:
    def __init__(self, body, status=200):
        self.body = body
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise HttpError(self)

    def json(self):
        return self.body


class MonthlyGmailSession:
    def __init__(
        self,
        labeled_threads,
        threads,
        label_status=200,
        unreadable_threads=(),
        label_exists=True,
        create_label_status=200,
    ):
        self.labeled_threads = labeled_threads
        self.threads = threads
        self.label_status = label_status
        self.unreadable_threads = set(unreadable_threads)
        self.label_exists = label_exists
        self.create_label_status = create_label_status
        self.gets = []
        self.sends = []
        self.modifies = []
        self.created_labels = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def get(self, url, **kwargs):
        self.gets.append((url, kwargs))
        if url == "https://openidconnect.googleapis.com/v1/userinfo":
            return Response({"email": "owner@example.com"})
        endpoint = url.removeprefix("https://gmail.googleapis.com/gmail/v1/users/me/")
        if endpoint == "labels":
            return Response(
                {"labels": [{"id": "Label_WH", "name": "WH"}] if self.label_exists else []}
            )
        if endpoint == "threads":
            return Response({"threads": [{"id": item} for item in self.labeled_threads]})
        if endpoint.startswith("threads/"):
            thread_id = endpoint.split("/", 1)[1]
            if thread_id in self.unreadable_threads:
                return Response({"error": {"status": "PERMISSION_DENIED"}}, status=403)
            return Response(self.threads[thread_id])
        raise AssertionError("Unexpected Gmail GET: " + url)

    def post(self, url, **kwargs):
        endpoint = url.removeprefix("https://gmail.googleapis.com/gmail/v1/users/me/")
        if endpoint == "messages/send":
            self.sends.append(kwargs)
            return Response(
                {
                    "id": "sent-message-" + str(len(self.sends)),
                    "threadId": kwargs["json"].get("threadId", "new-month-thread"),
                }
            )
        if endpoint.startswith("threads/") and endpoint.endswith("/modify"):
            self.modifies.append((endpoint, kwargs))
            return Response({"id": endpoint.split("/")[1]}, status=self.label_status)
        if endpoint == "labels":
            self.created_labels.append(kwargs)
            self.label_exists = True
            return Response({"id": "Label_WH"}, status=self.create_label_status)
        raise AssertionError("Unexpected Gmail POST: " + url)


def sent_message(session):
    raw = session.sends[0]["json"]["raw"]
    return BytesParser(policy=policy.default).parsebytes(
        base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    )


class MonthlyMailTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "gmail-token.json").write_text("{}", encoding="utf-8")
        self.report = self.root / "report.xlsx"
        self.report.write_bytes(b"synthetic monthly Excel file")
        self.config = {
            "sender": "owner@example.com",
            "recipients": ["configured@example.com"],
            "gmail_label": "WH",
        }

    def send(self, session, report_date=date(2026, 12, 1), saved_thread=None):
        with patch.object(mail_report, "_authorized_session", return_value=session):
            return mail_report._send_gmail(
                self.root,
                self.config,
                self.report,
                mail_report._month_subject(report_date),
                report_date,
                42,
                saved_thread,
            )

    def test_december_replies_only_to_december_even_when_november_is_newer(self):
        original_subject = "Re: " + SUBJECT_PREFIX + "12.2026"
        session = MonthlyGmailSession(
            ["nov-newest", "dec", "dec-previous-year"],
            {
                "nov-newest": month_thread("nov-newest", 500, SUBJECT_PREFIX + "11/2026"),
                "dec": month_thread("dec", 200, original_subject),
                "dec-previous-year": month_thread(
                    "dec-previous-year", 900, SUBJECT_PREFIX + "12/2025"
                ),
            },
        )
        result = self.send(session)
        self.assertEqual(session.sends[0]["json"]["threadId"], "dec")
        self.assertEqual(str(sent_message(session)["Subject"]), original_subject)
        self.assertEqual(sent_message(session)["In-Reply-To"], "<dec@example.com>")
        self.assertTrue(result["reply_all"])
        self.assertEqual(result["month"], "2026-12")

    def test_month_subject_accepts_common_separators_and_reply_prefixes(self):
        for month_text in ("11.2026", "11/2026", "11-2026"):
            with self.subTest(month_text=month_text):
                original_subject = "Re: RE: " + SUBJECT_PREFIX + month_text
                session = MonthlyGmailSession(
                    ["nov"], {"nov": month_thread("nov", 100, original_subject)}
                )
                result = self.send(session, report_date=date(2026, 11, 11))
                self.assertTrue(result["reply_all"])
                self.assertEqual(session.sends[0]["json"]["threadId"], "nov")
                self.assertEqual(str(sent_message(session)["Subject"]), original_subject)

    def test_no_current_month_thread_creates_new_thread_and_applies_same_wh_label(self):
        session = MonthlyGmailSession(
            ["nov"], {"nov": month_thread("nov", 500, SUBJECT_PREFIX + "11.2026")}
        )
        result = self.send(session)
        self.assertEqual(len(session.sends), 1)
        self.assertNotIn("threadId", session.sends[0]["json"])
        message = sent_message(session)
        self.assertEqual(str(message["Subject"]), mail_report._month_subject(date(2026, 12, 1)))
        self.assertIsNone(message["In-Reply-To"])
        self.assertIsNone(message["References"])
        self.assertEqual(
            [address for _name, address in getaddresses(message.get_all("To", []))],
            ["team@example.com"],
        )
        self.assertEqual(str(message["Cc"]), "cc@example.com")
        self.assertFalse(result["reply_all"])
        self.assertEqual(result["thread_id"], "new-month-thread")
        self.assertTrue(result["label_applied"])
        self.assertEqual(len(session.modifies), 1)
        self.assertEqual(session.modifies[0][0], "threads/new-month-thread/modify")
        self.assertEqual(session.modifies[0][1]["json"], {"addLabelIds": ["Label_WH"]})

    def test_existing_empty_wh_label_requires_template_even_with_configured_recipients(self):
        session = MonthlyGmailSession([], {})
        with self.assertRaisesRegex(mail_report.MailReportError, "luồng mẫu"):
            self.send(session)
        self.assertEqual(session.sends, [])

    def test_january_inherits_december_without_manual_recipients(self):
        self.config["recipients"] = []
        self.config["excluded_recipients"] = ["cc@example.com"]
        session = MonthlyGmailSession(
            ["dec"], {"dec": month_thread("dec", 500, SUBJECT_PREFIX + "12.2026")}
        )
        self.send(session, report_date=date(2027, 1, 1))
        message = sent_message(session)
        self.assertEqual(str(message["To"]), "team@example.com")
        self.assertIsNone(message["Cc"])
        self.assertIsNone(message["In-Reply-To"])
        self.assertNotIn("threadId", session.sends[0]["json"])

    def test_label_failure_after_successful_send_does_not_raise_or_send_twice(self):
        session = MonthlyGmailSession(
            ["nov"], {"nov": month_thread("nov", 500, SUBJECT_PREFIX + "11.2026")}, label_status=403
        )
        result = self.send(session)
        self.assertFalse(result["reply_all"])
        self.assertEqual(result["thread_id"], "new-month-thread")
        self.assertFalse(result["label_applied"])
        self.assertEqual(len(session.sends), 1)
        self.assertEqual(len(session.modifies), 1)

    def test_saved_current_month_thread_is_reused_if_wh_label_was_not_applied(self):
        session = MonthlyGmailSession(
            ["nov"],
            {
                "nov": month_thread("nov", 500, SUBJECT_PREFIX + "11/2026"),
                "saved-dec": month_thread("saved-dec", 100, SUBJECT_PREFIX + "12.2026"),
            },
        )
        result = self.send(session, saved_thread={"thread_id": "saved-dec"})
        self.assertEqual(session.sends[0]["json"]["threadId"], "saved-dec")
        self.assertTrue(result["reply_all"])
        self.assertEqual(result["thread_id"], "saved-dec")

    def test_unreadable_saved_thread_fails_instead_of_creating_duplicate_month_thread(self):
        session = MonthlyGmailSession([], {}, unreadable_threads=["saved-dec"])
        with self.assertRaises(mail_report.MailReportError):
            self.send(session, saved_thread={"thread_id": "saved-dec"})
        self.assertEqual(session.sends, [])

    def test_old_unknown_first_send_cannot_create_another_month_thread_without_wh_match(self):
        for label_threads in ([], ["oct"]):
            with self.subTest(label_threads=label_threads):
                session = MonthlyGmailSession(
                    label_threads,
                    {"oct": month_thread("oct", 100, SUBJECT_PREFIX + "10.2026")},
                )
                with self.assertRaisesRegex(mail_report.MailReportError, "Kiểm tra Gmail"):
                    self.send(
                        session,
                        report_date=date(2026, 11, 11),
                        saved_thread={
                            "thread_id": "",
                            "message_id": "",
                            "references_header": "",
                            "previous_state": "uncertain",
                        },
                    )
                self.assertEqual(session.sends, [])
                self.assertEqual(session.modifies, [])

    def test_old_unknown_first_send_can_continue_existing_matching_wh_thread(self):
        actual_subject = "Re: " + SUBJECT_PREFIX + "11.2026"
        session = MonthlyGmailSession(["nov"], {"nov": month_thread("nov", 100, actual_subject)})
        result = self.send(
            session,
            report_date=date(2026, 11, 11),
            saved_thread={
                "thread_id": "",
                "message_id": "",
                "references_header": "",
                "previous_state": "uncertain",
            },
        )
        self.assertTrue(result["reply_all"])
        self.assertEqual(len(session.sends), 1)
        self.assertEqual(session.sends[0]["json"]["threadId"], "nov")
        self.assertEqual(str(sent_message(session)["Subject"]), actual_subject)

    def test_matching_wh_thread_can_continue_when_old_cached_thread_is_unreadable(self):
        session = MonthlyGmailSession(
            ["dec"],
            {"dec": month_thread("dec", 100, SUBJECT_PREFIX + "12.2026")},
            unreadable_threads=["obsolete-dec"],
        )
        result = self.send(session, saved_thread={"thread_id": "obsolete-dec"})
        self.assertTrue(result["reply_all"])
        self.assertEqual(session.sends[0]["json"]["threadId"], "dec")

    def test_oauth_scopes_allow_applying_wh_label(self):
        self.assertIn("https://www.googleapis.com/auth/gmail.modify", mail_report.GMAIL_AUTH_SCOPES)

    def test_missing_wh_label_does_not_send_without_template(self):
        session = MonthlyGmailSession([], {}, label_exists=False)
        with self.assertRaisesRegex(mail_report.MailReportError, "luồng mẫu"):
            self.send(session)
        self.assertEqual(len(session.created_labels), 1)
        self.assertEqual(session.created_labels[0]["json"]["name"], "WH")
        self.assertEqual(session.sends, [])

    def test_failure_creating_wh_label_does_not_send_an_untracked_message(self):
        session = MonthlyGmailSession([], {}, label_exists=False, create_label_status=403)
        with self.assertRaises(mail_report.MailReportError):
            self.send(session)
        self.assertEqual(session.sends, [])

    def test_saved_thread_with_wrong_month_does_not_create_duplicate(self):
        session = MonthlyGmailSession(
            [], {"saved-nov": month_thread("saved-nov", 100, SUBJECT_PREFIX + "11.2026")}
        )
        with self.assertRaises(mail_report.MailReportError):
            self.send(session, saved_thread={"thread_id": "saved-nov"})
        self.assertEqual(session.sends, [])

    def test_confirm_caches_accepted_send_despite_label_failure_and_reuses_next_day(self):
        db = self.root / "bot.sqlite3"
        report_dir = self.root / "email-reports"
        report_dir.mkdir()
        staged_report = report_dir / "report.xlsx"
        staged_report.write_bytes(self.report.read_bytes())
        config = {
            **self.config,
            "senders": [self.config["sender"]],
            "template_path": self.report,
        }
        with closing(sqlite3.connect(db)) as cx, cx:
            mail_report._initialize(cx)
            cx.execute(
                """INSERT INTO pending_email_reports
                   (owner,report_path,created_at,state,sender,recipients,subject,
                    total_orders,report_date)
                   VALUES('local-bot', ?, ?, 'pending', ?, ?, ?, 42, '2026-12-01')""",
                (
                    str(staged_report),
                    time.time(),
                    config["sender"],
                    json.dumps(config["recipients"]),
                    mail_report._month_subject(date(2026, 12, 1)),
                ),
            )
        first_session = MonthlyGmailSession(
            ["nov"], {"nov": month_thread("nov", 500, SUBJECT_PREFIX + "11.2026")}, label_status=403
        )
        with (
            patch.object(mail_report, "_configuration", return_value=config),
            patch.object(mail_report, "_authorized_session", return_value=first_session),
        ):
            first = mail_report.confirm(db, self.root, "local-bot")
            self.assertTrue(first["ok"])
            with self.assertRaises(mail_report.MailReportError):
                mail_report.confirm(db, self.root, "local-bot")
        self.assertEqual(len(first_session.sends), 1)
        self.assertFalse(staged_report.exists())
        # A new day prepares a fresh workbook; Gmail thread state survives cleanup.
        staged_report.write_bytes(self.report.read_bytes())
        with closing(sqlite3.connect(db)) as cx, cx:
            self.assertEqual(
                cx.execute("SELECT state FROM pending_email_reports").fetchone()[0], "sent"
            )
            self.assertEqual(
                cx.execute("SELECT state,thread_id FROM email_month_threads").fetchone(),
                ("ready", "new-month-thread"),
            )
            cx.execute(
                """UPDATE pending_email_reports
                   SET state='pending',created_at=?,report_date='2026-12-02'""",
                (time.time(),),
            )
        # The first message never acquired WH, so only the saved thread can find it.
        second_session = MonthlyGmailSession(
            [],
            {"new-month-thread": month_thread("new-month-thread", 100, SUBJECT_PREFIX + "12.2026")},
        )
        with (
            patch.object(mail_report, "_configuration", return_value=config),
            patch.object(mail_report, "_authorized_session", return_value=second_session),
        ):
            second = mail_report.confirm(db, self.root, "local-bot")
        self.assertTrue(second["ok"])
        self.assertTrue(second["data"]["reply_all"])
        self.assertEqual(len(second_session.sends), 1)
        self.assertEqual(second_session.sends[0]["json"]["threadId"], "new-month-thread")
