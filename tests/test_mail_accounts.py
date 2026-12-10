"""Account switching never borrows another mailbox's tokens, thread or preview."""

from contextlib import closing
from datetime import date
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from dem_bot import mail_accounts, mail_report, team_report
from test_mail_report import workbook_fixture
from test_mail_reply_latest import FakeGmailSession, gmail_message


class MailAccountTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root / "bot.sqlite3"
        self.template = self.root / "template.xlsx"
        self.template.write_bytes(workbook_fixture())
        self.config = {
            "sender": "owner@example.com",
            "senders": ["owner@example.com"],
            "sender_policy": "account",
            "gmail_label": "WH",
            "recipients": [],
            "spreadsheet_id": "a" * 30,
            "sheet_gid": "1",
            "template_path": str(self.template),
            "subject": "Report",
        }
        self.activate("owner@example.com")

    def activate(self, sender):
        self.config = {**self.config, "sender": sender, "senders": [sender]}
        return mail_accounts.activate(self.root, self.config, {sender: {"token": sender}})

    def session(self, ids=("current",)):
        return FakeGmailSession(
            {None: {"threads": [{"id": value} for value in ids]}},
            {
                value: {
                    "id": value,
                    "messages": [
                        gmail_message(
                            value,
                            f"<{value}@example.com>",
                            1,
                            "Report tháng 12.2026",
                            To="owner@example.com, team@example.com",
                        )
                    ],
                }
                for value in ids
            },
        )

    def prepare(self):
        with (
            patch.object(mail_report, "_read_source", return_value=([("SPXVN123", "")], 1)),
            patch.object(mail_report, "_today", return_value=date(2026, 12, 8)),
            patch.object(mail_report, "_authorized_session", return_value=self.session()),
        ):
            return mail_report.prepare(self.db, self.root, "desktop")

    def test_switch_preserves_tokens_and_restores_account_recipients(self):
        mail_report.save_recipients(self.root, ["a-team@example.com"])
        a_token = mail_accounts.account_file(self.root, "owner@example.com").read_bytes()
        self.activate("other@example.com")
        self.assertEqual(
            mail_accounts.account_file(self.root, "owner@example.com").read_bytes(), a_token
        )
        self.assertEqual(mail_report._configuration(self.root)["recipients"], [])
        mail_report.save_recipients(self.root, ["b-team@example.com"])
        self.activate("owner@example.com")
        self.assertEqual(
            mail_report._configuration(self.root)["recipients"], ["a-team@example.com"]
        )
        self.activate("other@example.com")
        self.assertEqual(
            mail_report._configuration(self.root)["recipients"], ["b-team@example.com"]
        )

    def test_new_account_never_falls_back_to_legacy_token(self):
        (self.root / "gmail-token.json").write_text('{"token":"old"}')
        mail_accounts.account_file(self.root, "owner@example.com").unlink()
        token = mail_report._sender_token(self.root, self.config)
        self.assertFalse(token.exists())
        self.assertNotEqual(token.name, "gmail-token.json")

    def test_preview_is_read_only_and_reports_sender_thread_and_recipients(self):
        result = self.prepare()
        self.assertEqual(result["data"]["sender"], "owner@example.com")
        self.assertEqual(result["data"]["mail_preview"]["thread_id"], "current")
        self.assertIn("team@example.com", result["message"])

    def test_switch_after_prepare_cannot_send_old_pending_report(self):
        self.prepare()
        self.activate("other@example.com")
        with patch.object(mail_report, "_send_gmail") as send:
            with self.assertRaisesRegex(mail_report.MailReportError, "tạo lại phiếu"):
                mail_report.confirm(self.db, self.root, "desktop")
            send.assert_not_called()

    def test_other_account_month_does_not_block_current_sender(self):
        self.prepare()
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute(
                "INSERT INTO email_month_threads VALUES(?,?,?,?,?,?,?)",
                (
                    "other@example.com",
                    "2026-12",
                    "other-thread",
                    "<other@example.com>",
                    "",
                    "ready",
                    1,
                ),
            )
        session = self.session()
        with patch.object(mail_report, "_authorized_session", return_value=session):
            result = mail_report.confirm(self.db, self.root, "desktop")
        self.assertEqual(result["data"]["sender"], "owner@example.com")
        self.assertEqual(len(session.posts), 1)
        self.assertEqual(session.posts[0][1]["json"]["threadId"], "current")
        with closing(sqlite3.connect(self.db)) as cx:
            self.assertEqual(
                cx.execute(
                    "SELECT thread_id FROM email_month_threads WHERE sender='other@example.com'"
                ).fetchone()[0],
                "other-thread",
            )
        with patch.object(mail_report, "_send_gmail") as send:
            with self.assertRaises(mail_report.MailReportError):
                mail_report.confirm(self.db, self.root, "desktop")
            send.assert_not_called()

    def test_multiple_matching_threads_block_preview_without_sending(self):
        session = self.session(("one", "two"))
        with patch.object(mail_report, "_authorized_session", return_value=session):
            with self.assertRaisesRegex(mail_report.MailReportError, "nhiều luồng"):
                mail_report._prepare_mail_preview(self.root, self.config, date(2026, 12, 8))
        self.assertEqual(session.posts, [])

    def test_changed_recipients_after_preview_block_delivery(self):
        self.prepare()
        session = self.session()
        session.threads["current"]["messages"][0]["payload"]["headers"].append(
            {"name": "Cc", "value": "new@example.com"}
        )
        with patch.object(mail_report, "_authorized_session", return_value=session):
            result = mail_report.confirm(self.db, self.root, "desktop")
        self.assertEqual(result["code"], "email_preview_changed")
        self.assertEqual(session.posts, [])
        with closing(sqlite3.connect(self.db)) as cx:
            row = cx.execute("SELECT state,report_path FROM pending_email_reports").fetchone()
        self.assertEqual(row[0], "pending")
        attachment = Path(row[1]).read_bytes()
        with patch.object(mail_report, "_authorized_session", return_value=session):
            result = mail_report.confirm(self.db, self.root, "desktop")
        self.assertTrue(result["ok"])
        self.assertEqual(len(session.posts), 1)
        self.assertTrue(attachment)

    def test_legacy_thread_is_not_assigned_to_new_account(self):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            mail_report._initialize(cx)
            cx.execute(
                "INSERT INTO email_month_threads VALUES(?,?,?,?,?,?,?)",
                ("", "2026-12", "old-thread", "<old@example.com>", "", "ready", 1),
            )
            result = mail_report._reserve_month_thread(
                cx, "new@example.com", "2026-12", adopt_legacy=False
            )
            self.assertIsNone(result)
            self.assertEqual(
                cx.execute("SELECT thread_id FROM email_month_threads WHERE sender=''").fetchone()[
                    0
                ],
                "old-thread",
            )

    def test_failed_oauth_does_not_change_active_account(self):
        old = (self.root / "email-report.json").read_bytes()
        with patch(
            "scripts.setup_mail_report.authorize_gmail_identity", side_effect=ValueError("denied")
        ):
            with self.assertRaises(ValueError):
                team_report.configure(self.root)
        self.assertEqual((self.root / "email-report.json").read_bytes(), old)

    def test_scheduled_runner_supplied_token_only_maps_to_active_sender(self):
        from scripts.send_mail_report import setup_data_dir

        config = {**self.config, "senders": ["owner@example.com", "other@example.com"]}
        with patch.dict(
            "os.environ",
            {"GMAIL_TOKEN": '{"token":"injected-test"}', "EMAIL_REPORT_CONFIG": json.dumps(config)},
            clear=True,
        ):
            setup_data_dir(self.root)
        self.assertEqual(
            json.loads(mail_accounts.account_file(self.root, "owner@example.com").read_text())[
                "token"
            ],
            "injected-test",
        )
        self.assertFalse(mail_accounts.account_file(self.root, "other@example.com").exists())

    def test_secret_export_uses_current_account_instead_of_stale_legacy(self):
        from scripts import export_github_secrets

        (self.root / "gmail-token.json").write_text('{"token":"stale-test"}')
        with (
            patch.object(export_github_secrets, "DATA_DIR", self.root),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            export_github_secrets.main()
        self.assertNotIn("stale-test", output.getvalue())
        self.assertIn('"token": "owner@example.com"', output.getvalue())

    def test_delivery_history_survives_reused_filename_after_cleanup(self):
        for _ in range(2):
            self.prepare()
            with patch.object(mail_report, "_authorized_session", return_value=self.session()):
                mail_report.confirm(self.db, self.root, "desktop")
        with closing(sqlite3.connect(self.db)) as cx:
            rows = cx.execute(
                "SELECT sender,state,thread_id FROM email_delivery_history"
            ).fetchall()
        self.assertEqual(rows, [("owner@example.com", "sent", "current")] * 2)

    def test_uncertain_current_account_still_blocks_same_day_retry(self):
        self.prepare()
        with patch.object(
            mail_report, "_send_gmail", side_effect=mail_report.MailDeliveryUncertain("unknown")
        ):
            with self.assertRaises(mail_report.MailDeliveryUncertain):
                mail_report.confirm(self.db, self.root, "desktop")
        self.prepare()
        with patch.object(mail_report, "_send_gmail") as send:
            with self.assertRaisesRegex(mail_report.MailReportError, "Kiểm tra Gmail"):
                mail_report.confirm(self.db, self.root, "desktop")
            send.assert_not_called()
        with closing(sqlite3.connect(self.db)) as cx:
            self.assertEqual(
                cx.execute("SELECT state FROM email_delivery_history").fetchone()[0], "uncertain"
            )

    def test_missing_current_thread_previews_new_month_from_previous_recipients(self):
        session = self.session()
        message = session.threads["current"]["messages"][0]
        for header in message["payload"]["headers"]:
            if header["name"] == "Subject":
                header["value"] = "Report tháng 11.2026"
        with patch.object(mail_report, "_authorized_session", return_value=session):
            preview = mail_report._prepare_mail_preview(self.root, self.config, date(2026, 12, 8))
        self.assertEqual(preview["thread_id"], "")
        self.assertEqual(preview["to"], ["team@example.com"])
        self.assertIn("Tạo luồng tháng mới", mail_report._preview_message(preview))
        self.assertEqual(session.posts, [])


if __name__ == "__main__":
    unittest.main()
