"""Regression coverage for upgrading saved Gmail grants to label support."""

import builtins
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from dem_bot import mail_report
from scripts import setup_mail_report


class MailSetupScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.sender = "owner@example.com"
        self.template = self.root / "template.xlsx"
        self.template.write_bytes(b"unchanged template")
        self.config = {
            "spreadsheet_id": "17mGAO7SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss",
            "sheet_gid": "1404098047",
            "vndb_column": "F",
            "vndl_column": "J",
            "template_path": str(self.template),
            "sender": self.sender,
            "senders": [self.sender],
            "gmail_label": "WH",
            "recipients": ["team@example.com", "warehouse@example.com"],
            "subject": "Warehouse report",
            "retained_setting": {"enabled": True},
        }
        self.config_path = self.root / "email-report.json"
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        self.token_path = self.root / "gmail-token.json"

    @staticmethod
    def complete_token():
        return {"token": "test-token", "scopes": list(mail_report.GMAIL_AUTH_SCOPES)}

    def write_token(self, token):
        self.token_path.write_text(json.dumps(token), encoding="utf-8")

    def test_missing_modify_permission_reauthorizes_existing_sender_once(self):
        legacy = self.complete_token()
        legacy["scopes"].remove(mail_report.GMAIL_MODIFY_SCOPE)
        self.write_token(legacy)
        replacement = self.complete_token()
        authorize = mock.Mock(return_value=replacement)

        setup_mail_report.update_senders(self.root, [self.sender], authorize=authorize)
        setup_mail_report.update_senders(self.root, [self.sender], authorize=authorize)

        authorize.assert_called_once_with(self.root, self.sender)
        self.assertEqual(json.loads(self.token_path.read_text(encoding="utf-8")), replacement)
        self.assertEqual(json.loads(self.config_path.read_text(encoding="utf-8")), self.config)

    def test_complete_saved_grant_is_retained_without_authorization(self):
        token = self.complete_token()
        self.write_token(token)
        original_bytes = self.token_path.read_bytes()
        authorize = mock.Mock(side_effect=AssertionError("Unexpected authorization"))

        setup_mail_report.update_senders(self.root, [self.sender], authorize=authorize)

        authorize.assert_not_called()
        self.assertEqual(self.token_path.read_bytes(), original_bytes)
        self.assertEqual(json.loads(self.config_path.read_text(encoding="utf-8")), self.config)

    def test_malformed_token_is_replaced_without_changing_report_configuration(self):
        self.token_path.write_text("{malformed", encoding="utf-8")
        replacement = self.complete_token()
        authorize = mock.Mock(return_value=replacement)

        updated = setup_mail_report.update_senders(self.root, [self.sender], authorize=authorize)

        authorize.assert_called_once_with(self.root, self.sender)
        self.assertEqual(updated, self.config)
        self.assertEqual(json.loads(self.config_path.read_text(encoding="utf-8")), self.config)
        self.assertEqual(json.loads(self.token_path.read_text(encoding="utf-8")), replacement)
        self.assertEqual(self.template.read_bytes(), b"unchanged template")

    def test_runtime_rejects_legacy_grant_before_loading_google_auth(self):
        legacy = self.complete_token()
        legacy["scopes"].remove(mail_report.GMAIL_MODIFY_SCOPE)
        self.write_token(legacy)
        original_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name == "google" or name.startswith("google."):
                raise AssertionError("Legacy grant reached Google authentication")
            return original_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=guarded_import):
            with self.assertRaisesRegex(mail_report.MailReportError, "CAU_HINH_GUI_MAIL.bat"):
                mail_report._authorized_session(self.token_path, mail_report.GMAIL_AUTH_SCOPES)


if __name__ == "__main__":
    unittest.main()
