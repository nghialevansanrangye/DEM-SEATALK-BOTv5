"""Offline checks for refreshing an unsent Excel report before confirmation."""

from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from dem_bot import mail_report
from tests.test_mail_report import workbook_fixture


class ReprepareMailTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.template = self.root / "template.xlsx"
        self.template.write_bytes(workbook_fixture())
        self.db = self.data / "bot.sqlite3"
        self.owner = "local-bot"
        self.report_date = date(2026, 11, 11)
        self.config = {
            "spreadsheet_id": "17mGAO7SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss",
            "sheet_gid": "1404098047",
            "template_path": str(self.template),
            "sender": "owner@example.com",
            "recipients": ["first@example.com"],
            "gmail_label": "WH",
            "subject": "Monthly report",
        }
        (self.data / "email-report.json").write_text(json.dumps(self.config), encoding="utf-8")
        (self.data / "gmail-token.json").write_text("{}", encoding="utf-8")

    def prepare(self, entries=None, total=7):
        with (
            patch.object(
                mail_report,
                "_read_source",
                return_value=(entries or [("VNDB-OLD", "")], total),
            ),
            patch.object(mail_report, "_today", return_value=self.report_date),
        ):
            return mail_report.prepare(self.db, self.data, self.owner)

    def pending(self):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.row_factory = sqlite3.Row
            row = cx.execute(
                "SELECT * FROM pending_email_reports WHERE owner=?", (self.owner,)
            ).fetchone()
            return dict(row)

    def test_reprepare_refreshes_sheet_and_recipients_then_confirms_only_latest_report(self):
        first = self.prepare()
        self.assertFalse(first["data"]["replaced_pending"])
        first_row = self.pending()
        first_path = Path(first_row["report_path"])
        first_bytes = first_path.read_bytes()
        old_created_at = time.time() - 900
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute(
                "UPDATE pending_email_reports SET created_at=? WHERE owner=?",
                (old_created_at, self.owner),
            )
        mail_report.save_recipients(self.data, ["latest@example.com"])

        second = self.prepare(entries=[("VNDB-NEW", "VNDL-NEW")], total=42)
        self.assertTrue(second["data"]["replaced_pending"])
        latest = self.pending()
        latest_path = Path(latest["report_path"])
        self.assertNotEqual(first["data"]["filename"], second["data"]["filename"])
        self.assertNotEqual(first_path, latest_path)
        self.assertEqual(first_path.read_bytes(), first_bytes)
        self.assertEqual(latest["state"], "pending")
        self.assertEqual(latest["total_orders"], 2)
        self.assertEqual(json.loads(latest["recipients"]), ["latest@example.com"])
        self.assertGreater(latest["created_at"], old_created_at)
        self.assertEqual(latest["report_date"], "2026-11-11")
        with zipfile.ZipFile(latest_path) as archive:
            sheet = archive.read("xl/worksheets/sheet1.xml")
        self.assertIn(b"VNDB-NEW", sheet)
        self.assertIn(b"VNDL-NEW", sheet)
        self.assertNotIn(b"VNDB-OLD", sheet)

        sent = {
            "sender": self.config["sender"],
            "month": "2026-11",
            "thread_id": "month-thread",
            "message_id": "<latest@example.com>",
            "references_header": "<latest@example.com>",
            "reply_all": True,
            "recipients": ["latest@example.com"],
            "label_applied": True,
        }
        with patch.object(mail_report, "_send_gmail", return_value=sent) as send:
            result = mail_report.confirm(self.db, self.data, self.owner)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2], latest_path.resolve())
        self.assertEqual(send.call_args.args[5], 2)
        self.assertEqual(send.call_args.args[1]["recipients"], ["latest@example.com"])
        self.assertTrue(result["ok"])
        self.assertEqual(self.pending()["state"], "sent")
        self.assertFalse(first_path.exists())
        self.assertFalse(latest_path.exists())

    def test_active_sending_is_never_replaced_and_temporary_new_file_is_removed(self):
        self.prepare()
        original_path = Path(self.pending()["report_path"])
        original_bytes = original_path.read_bytes()
        original_files = set((self.data / "email-reports").iterdir())
        for age in (0, 3600):
            with self.subTest(seconds_since_creation=age):
                with closing(sqlite3.connect(self.db)) as cx, cx:
                    cx.execute(
                        """UPDATE pending_email_reports
                           SET state='sending',created_at=? WHERE owner=?""",
                        (time.time() - age, self.owner),
                    )
                previous = self.pending()
                with self.assertRaises(mail_report.MailReportError):
                    self.prepare(entries=[("VNDB-NEW", "VNDL-NEW")], total=42)
                self.assertEqual(self.pending(), previous)
                self.assertEqual(set((self.data / "email-reports").iterdir()), original_files)
                self.assertEqual(original_path.read_bytes(), original_bytes)

    def test_reprepare_resets_old_actor_and_can_authorize_new_seatalk_actor(self):
        old_actor = "a" * 64
        new_actor = "b" * 64
        self.prepare()
        mail_report.authorize_seatalk_sender(self.db, self.owner, old_actor)
        self.assertTrue(mail_report.seatalk_sender_can_confirm(self.db, self.owner, old_actor))

        self.prepare(entries=[("VNDB-NEW", "")], total=42)
        self.assertEqual(self.pending()["authorized_actor"], "desktop")
        self.assertFalse(mail_report.seatalk_sender_can_confirm(self.db, self.owner, old_actor))
        mail_report.authorize_seatalk_sender(self.db, self.owner, new_actor)
        self.assertTrue(mail_report.seatalk_sender_can_confirm(self.db, self.owner, new_actor))
        self.assertFalse(mail_report.seatalk_sender_can_confirm(self.db, self.owner, old_actor))

    def test_failed_sheet_refresh_preserves_previous_pending_report(self):
        self.prepare()
        previous = self.pending()
        original_path = Path(previous["report_path"])
        original_bytes = original_path.read_bytes()
        with patch.object(
            mail_report,
            "_read_source",
            side_effect=mail_report.MailReportError("Sheet unavailable"),
        ):
            with self.assertRaises(mail_report.MailReportError):
                mail_report.prepare(self.db, self.data, self.owner)
        self.assertEqual(self.pending(), previous)
        self.assertEqual(original_path.read_bytes(), original_bytes)
        self.assertEqual(list((self.data / "email-reports").iterdir()), [original_path])
