import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from dem_bot import team_report


class TeamReportTests(unittest.TestCase):
    def test_uses_signed_in_sender_and_shared_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch(
                "scripts.setup_mail_report.authorize_gmail_identity",
                return_value=({"token": "test-only"}, "colleague@shopee.com"),
            ):
                config = team_report.configure(folder)
            defaults = json.loads(team_report.defaults_path().read_text(encoding="utf-8"))
            self.assertEqual(config["sender"], "colleague@shopee.com")
            self.assertEqual(config["senders"], ["colleague@shopee.com"])
            for key in defaults:
                self.assertEqual(config[key], defaults[key])
            self.assertTrue(Path(config["template_path"]).is_file())

    def test_external_email_does_not_replace_existing_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "email-report.json"
            config.write_text('{"keep":true}')
            with patch(
                "scripts.setup_mail_report.authorize_gmail_identity",
                return_value=({"token": "test-only"}, "other@gmail.com"),
            ):
                with self.assertRaises(ValueError):
                    team_report.configure(folder)
            self.assertEqual(config.read_text(), '{"keep":true}')
            self.assertEqual(len(list(Path(folder).iterdir())), 1)

    def test_shared_defaults_have_no_sender_or_credentials(self):
        defaults = json.loads(team_report.defaults_path().read_text(encoding="utf-8"))
        self.assertFalse(
            {"sender", "senders", "token", "refresh_token", "client_secret", "template_path"}
            & defaults.keys()
        )
