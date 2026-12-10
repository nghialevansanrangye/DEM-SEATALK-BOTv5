"""Offline checks for cleaning generated Excel copies after a successful send."""

from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from dem_bot import mail_report
from tests.test_mail_report import workbook_fixture


class SentMailCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.template = self.root / "template.xlsx"
        self.template_bytes = workbook_fixture()
        self.template.write_bytes(self.template_bytes)
        self.db = self.data / "bot.sqlite3"
        self.owner = "local-bot"
        config = {
            "spreadsheet_id": "17mGAO7SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss",
            "sheet_gid": "1404098047",
            "template_path": str(self.template),
            "sender": "owner@example.com",
            "recipients": ["team@example.com"],
            "gmail_label": "WH",
            "subject": "Monthly report",
        }
        (self.data / "email-report.json").write_text(json.dumps(config), encoding="utf-8")
        (self.data / "gmail-token.json").write_text("{}", encoding="utf-8")
        with (
            patch.object(mail_report, "_read_source", return_value=([("VNDB-NEW", "")], 42)),
            patch.object(mail_report, "_today", return_value=date(2026, 11, 11)),
        ):
            prepared = mail_report.prepare(self.db, self.data, self.owner)
        self.report = self.data / "email-reports" / prepared["data"]["filename"]
        self.report_bytes = self.report.read_bytes()
        self.other_preview = self.report.parent / "another-preview.xlsx"
        self.other_preview.write_bytes(b"older replaced preview")
        self.failed_report = self.report.parent / "failed-report.xlsx"
        self.failed_report.write_bytes(b"old unsuccessful report")
        self.notes = self.report.parent / "notes.txt"
        self.notes.write_text("Unrelated file", encoding="utf-8")
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute(
                """INSERT INTO pending_email_reports
                   (owner,report_path,created_at,state,sender,recipients,subject,
                    total_orders,report_date)
                   VALUES('old-failed-owner', ?, 1, 'error', ?, ?, 'Old failed report', 1,
                          '2026-11-10')""",
                (
                    str(self.failed_report),
                    config["sender"],
                    json.dumps(config["recipients"]),
                ),
            )
        self.sent = {
            "sender": config["sender"],
            "month": "2026-11",
            "thread_id": "month-thread",
            "message_id": "<sent@example.com>",
            "references_header": "<sent@example.com>",
            "reply_all": True,
            "recipients": config["recipients"],
            "label_applied": True,
        }

    def states(self):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            pending = cx.execute(
                "SELECT state FROM pending_email_reports WHERE owner=?", (self.owner,)
            ).fetchone()[0]
            thread = cx.execute("SELECT state FROM email_month_threads").fetchone()
        return pending, thread[0] if thread else None

    def assert_template_preserved(self):
        self.assertEqual(self.template.read_bytes(), self.template_bytes)
        self.assertEqual(self.notes.read_text(encoding="utf-8"), "Unrelated file")

    def assert_old_reports_preserved(self):
        self.assert_template_preserved()
        self.assertEqual(self.other_preview.read_bytes(), b"older replaced preview")
        self.assertEqual(self.failed_report.read_bytes(), b"old unsuccessful report")

    def assert_old_reports_deleted(self):
        self.assert_template_preserved()
        self.assertFalse(self.other_preview.exists())
        self.assertFalse(self.failed_report.exists())

    def test_success_commits_sent_state_before_deleting_current_and_old_generated_reports(self):
        events = []
        original_unlink = Path.unlink

        def accepted_send(*_args):
            self.assertEqual(self.report.read_bytes(), self.report_bytes)
            self.assertEqual(self.states(), ("sending", "sending"))
            events.append("send")
            return self.sent

        def delete_after_commit(path, *args, **kwargs):
            if path == self.report.resolve():
                # A separate database connection sees both successful commits.
                self.assertEqual(self.states(), ("sent", "ready"))
                events.append("delete")
            return original_unlink(path, *args, **kwargs)

        with (
            patch.object(mail_report, "_send_gmail", side_effect=accepted_send) as send,
            patch.object(Path, "unlink", autospec=True, side_effect=delete_after_commit),
        ):
            result = mail_report.confirm(self.db, self.data, self.owner)
        send.assert_called_once()
        self.assertEqual(events, ["send", "delete"])
        self.assertTrue(result["ok"])
        self.assertTrue(result["data"]["file_deleted"])
        self.assertEqual(result["data"]["deleted_files"], 3)
        self.assertEqual(result["data"]["cleanup_remaining"], 0)
        self.assertTrue(result["data"]["cleanup_complete"])
        self.assertFalse(self.report.exists())
        self.assert_old_reports_deleted()
        with patch.object(mail_report, "_send_gmail") as repeat_send:
            with self.assertRaises(mail_report.MailReportError):
                mail_report.confirm(self.db, self.data, self.owner)
        repeat_send.assert_not_called()

    def test_send_failure_keeps_attachment_for_inspection_or_retry(self):
        with patch.object(
            mail_report, "_send_gmail", side_effect=mail_report.MailReportError("Send rejected")
        ):
            with self.assertRaises(mail_report.MailReportError):
                mail_report.confirm(self.db, self.data, self.owner)
        self.assertEqual(self.report.read_bytes(), self.report_bytes)
        self.assertEqual(self.states()[0], "error")
        self.assert_old_reports_preserved()

    def test_uncertain_delivery_keeps_attachment(self):
        with patch.object(
            mail_report,
            "_send_gmail",
            side_effect=mail_report.MailDeliveryUncertain("Send result unknown"),
        ):
            with self.assertRaises(mail_report.MailDeliveryUncertain):
                mail_report.confirm(self.db, self.data, self.owner)
        self.assertEqual(self.report.read_bytes(), self.report_bytes)
        self.assertEqual(self.states(), ("error", "uncertain"))
        self.assert_old_reports_preserved()

    def test_failure_to_save_successful_month_state_keeps_attachment(self):
        with (
            patch.object(mail_report, "_send_gmail", return_value=self.sent),
            patch.object(
                mail_report,
                "_finish_month_thread",
                side_effect=mail_report.MailDeliveryUncertain("State could not be saved"),
            ),
        ):
            with self.assertRaises(mail_report.MailDeliveryUncertain):
                mail_report.confirm(self.db, self.data, self.owner)
        self.assertEqual(self.report.read_bytes(), self.report_bytes)
        self.assertEqual(self.states()[0], "error")
        self.assert_old_reports_preserved()

    def test_locked_attachment_returns_success_with_cleanup_warning_and_never_resends(self):
        original_unlink = Path.unlink

        def locked_file(path, *args, **kwargs):
            if path == self.report.resolve():
                raise PermissionError("Synthetic file lock")
            return original_unlink(path, *args, **kwargs)

        with (
            patch.object(mail_report, "_send_gmail", return_value=self.sent) as send,
            patch.object(Path, "unlink", autospec=True, side_effect=locked_file),
        ):
            result = mail_report.confirm(self.db, self.data, self.owner)
        send.assert_called_once()
        self.assertTrue(result["ok"])
        self.assertFalse(result["data"]["file_deleted"])
        self.assertEqual(result["data"]["deleted_files"], 2)
        self.assertEqual(result["data"]["cleanup_remaining"], 1)
        self.assertFalse(result["data"]["cleanup_complete"])
        self.assertRegex(result["message"], r"(?i)(?:chưa|không).*xóa")
        self.assertEqual(self.states(), ("sent", "ready"))
        self.assertEqual(self.report.read_bytes(), self.report_bytes)
        self.assert_old_reports_deleted()
        with patch.object(mail_report, "_send_gmail") as repeat_send:
            with self.assertRaises(mail_report.MailReportError):
                mail_report.confirm(self.db, self.data, self.owner)
        repeat_send.assert_not_called()

    def test_successful_send_with_failed_wh_label_still_deletes_attachment(self):
        sent_without_label = {**self.sent, "label_applied": False}
        with patch.object(mail_report, "_send_gmail", return_value=sent_without_label):
            result = mail_report.confirm(self.db, self.data, self.owner)
        self.assertTrue(result["ok"])
        self.assertFalse(result["data"]["label_applied"])
        self.assertTrue(result["data"]["file_deleted"])
        self.assertFalse(self.report.exists())
        self.assertEqual(self.states(), ("sent", "ready"))
        self.assert_old_reports_deleted()

    def test_original_template_inside_report_folder_is_excluded_from_cleanup(self):
        inside_template = self.report.parent / "original-template.xlsx"
        self.template.rename(inside_template)
        self.template = inside_template
        config_path = self.data / "email-report.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["template_path"] = str(self.template)
        config_path.write_text(json.dumps(config), encoding="utf-8")
        with patch.object(mail_report, "_send_gmail", return_value=self.sent):
            result = mail_report.confirm(self.db, self.data, self.owner)
        self.assertTrue(result["ok"])
        self.assertFalse(self.report.exists())
        self.assert_old_reports_deleted()

    def test_other_jobs_still_pending_or_sending_keep_their_active_attachments(self):
        active_paths = []
        with closing(sqlite3.connect(self.db)) as cx, cx:
            for state in ("pending", "sending"):
                path = self.report.parent / (state + "-other-owner.xlsx")
                path.write_bytes(state.encode("ascii"))
                active_paths.append(path)
                cx.execute(
                    """INSERT INTO pending_email_reports
                       (owner,report_path,created_at,state,sender,recipients,subject,
                        total_orders,report_date)
                       VALUES(?, ?, ?, ?, 'owner@example.com', '[]', 'Active report', 1,
                              '2026-11-11')""",
                    (
                        "other-" + state,
                        str(path),
                        time.time() if state == "pending" else 1,
                        state,
                    ),
                )
        with patch.object(mail_report, "_send_gmail", return_value=self.sent):
            result = mail_report.confirm(self.db, self.data, self.owner)
        self.assertTrue(result["ok"])
        self.assertFalse(self.report.exists())
        self.assert_old_reports_deleted()
        for path, expected in zip(active_paths, (b"pending", b"sending")):
            self.assertEqual(path.read_bytes(), expected)

    def test_expired_pending_report_from_other_job_is_also_cleaned(self):
        expired_report = self.report.parent / "expired-pending.xlsx"
        expired_report.write_bytes(b"expired pending report")
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute(
                """INSERT INTO pending_email_reports
                   (owner,report_path,created_at,state,sender,recipients,subject,
                    total_orders,report_date)
                   VALUES('expired-owner', ?, 1, 'pending', 'owner@example.com', '[]',
                          'Expired report', 1, '2026-11-10')""",
                (str(expired_report),),
            )
        with patch.object(mail_report, "_send_gmail", return_value=self.sent):
            result = mail_report.confirm(self.db, self.data, self.owner)
        self.assertTrue(result["ok"])
        self.assertFalse(expired_report.exists())
        self.assertFalse(self.report.exists())
        self.assert_old_reports_deleted()
        self.assertEqual(result["data"]["deleted_files"], 4)

    def test_locked_old_preview_warns_without_hiding_successful_current_file_deletion(self):
        original_unlink = Path.unlink

        def locked_old_preview(path, *args, **kwargs):
            if path == self.other_preview.resolve():
                raise PermissionError("Synthetic old file lock")
            return original_unlink(path, *args, **kwargs)

        with (
            patch.object(mail_report, "_send_gmail", return_value=self.sent),
            patch.object(Path, "unlink", autospec=True, side_effect=locked_old_preview),
        ):
            result = mail_report.confirm(self.db, self.data, self.owner)
        self.assertTrue(result["ok"])
        self.assertTrue(result["data"]["file_deleted"])
        self.assertEqual(result["data"]["cleanup_remaining"], 1)
        self.assertFalse(result["data"]["cleanup_complete"])
        self.assertEqual(self.states(), ("sent", "ready"))
        self.assertFalse(self.report.exists())
        self.assertFalse(self.failed_report.exists())
        self.assertEqual(self.other_preview.read_bytes(), b"older replaced preview")
        self.assert_template_preserved()
