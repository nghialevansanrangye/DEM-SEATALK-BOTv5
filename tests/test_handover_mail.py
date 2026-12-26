import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from dem_bot import handover_mail as hm
from dem_bot.commands import default_registry


class HandoverMailTests(unittest.TestCase):
    def test_recreate_keeps_latest_and_removes_old_workbook(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "handover"
            folder.mkdir()
            with patch.object(hm.mail, "_configuration", return_value={"sender": "me@example.com"}):
                for index in range(3):
                    attachment = folder / f"report-{index}.xlsx"
                    attachment.write_bytes(str(index).encode())
                    report = dict(self.report(), report_path=str(attachment))
                    hm.prepare(tmp, "owner", report)
                    saved = json.loads(hm.pending_path(tmp, "owner").read_text(encoding="utf-8"))
                    self.assertEqual(saved["report_path"], str(attachment))
                    self.assertEqual(list(folder.glob("*.xlsx")), [attachment])
                hm.prepare(tmp, "owner", report)
                self.assertTrue(attachment.exists())

    def test_cleanup_preserves_external_and_shared_workbooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            external = Path(tmp) / "outside.xlsx"
            external.write_bytes(b"file")
            hm.remove_old_attachment(tmp, {"report_path": str(external)})
            self.assertTrue(external.exists())
            folder = Path(tmp) / "handover"
            folder.mkdir()
            shared = folder / "shared.xlsx"
            shared.write_bytes(b"file")
            report = dict(self.report(), report_path=str(shared))
            hm.pending_path(tmp, "other").write_text(json.dumps(report), encoding="utf-8")
            hm.remove_old_attachment(tmp, report)
            self.assertTrue(shared.exists())

    def test_spx_authorization_is_independent_and_owner_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = hm.pending_path(tmp, "owner")
            path.parent.mkdir()
            path.write_text(json.dumps(self.report()), encoding="utf-8")
            self.assertFalse(hm.actor_can_confirm(tmp, "owner", "a" * 64))
            hm.authorize_actor(tmp, "owner", "a" * 64)
            self.assertTrue(hm.actor_can_confirm(tmp, "owner", "a" * 64))
            self.assertFalse(hm.actor_can_confirm(tmp, "owner", "b" * 64))
            self.assertFalse(hm.actor_can_confirm(tmp, "other", "a" * 64))

    def report(self):
        return {
            "date": "2026-11-19",
            "email_ready": True,
            "sender": "me@example.com",
            "email_body": "Nội dung đã xem",
            "report_path": "report.xlsx",
            "sources": [
                {
                    "thread_id": "thread1",
                    "headers": {
                        "subject": "Hàng WH SPX",
                        "message-id": "<original@example.com>",
                        "from": "SPX <sender@example.com>",
                        "to": "me@example.com, team@example.com",
                        "cc": "cc@example.com, team@example.com",
                    },
                }
            ],
        }

    def test_reply_all_and_attachment(self):
        message, thread = hm.build_message(self.report(), "me@example.com", b"file")
        self.assertEqual(thread, "thread1")
        self.assertEqual(str(message["To"]), "sender@example.com, team@example.com")
        self.assertEqual(str(message["Cc"]), "cc@example.com")
        self.assertEqual(str(message["In-Reply-To"]), "<original@example.com>")
        self.assertEqual(next(message.iter_attachments()).get_payload(decode=True), b"file")
        self.assertEqual(message.get_body().get_content().strip(), "Nội dung đã xem")

    def test_multiple_threads_not_guessed(self):
        report = self.report()
        report["sources"].append({"thread_id": "other"})
        with self.assertRaises(hm.mail.MailReportError):
            hm.build_message(report, "me@example.com", b"file")

    def test_confirm_once_and_uncertain_never_retried(self):
        for failure in (False, True):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                report = self.report()
                report.update(email_ready=False, unknown=['SPXVN01'], spx_unknown_extra=['SPXVN02'])
                folder = Path(tmp) / "handover"
                folder.mkdir()
                attachment = folder / "report.xlsx"
                attachment.write_bytes(b"file")
                report.update(
                    report_path=str(attachment), report_sha256=hashlib.sha256(b"file").hexdigest()
                )
                hm.pending_path(tmp, "owner").write_text(json.dumps(report), encoding="utf-8")
                session = MagicMock()
                session.__enter__.return_value = session
                session.post.return_value.json.return_value = {"id": "sent1", "threadId": "thread1"}
                if failure:
                    session.post.side_effect = TimeoutError()
                with (
                    patch.object(
                        hm.mail, "_configuration", return_value={"sender": "me@example.com"}
                    ),
                    patch.object(hm.mail, "_authorized_session", return_value=session),
                    patch(
                        "dem_bot.handover.gmail_get",
                        return_value={"emailAddress": "me@example.com"},
                    ),
                ):
                    if failure:
                        with self.assertRaises(hm.mail.MailReportError):
                            hm.confirm(tmp, "owner")
                    else:
                        self.assertTrue(hm.confirm(tmp, "owner")["ok"])
                    with self.assertRaises(hm.mail.MailReportError):
                        hm.confirm(tmp, "owner")
                    self.assertEqual(session.post.call_count, 1)

    def test_separate_confirmation_command(self):
        self.assertEqual(
            default_registry().parse("xác nhận gửi mail SPX").command_id, "handover.confirm"
        )
