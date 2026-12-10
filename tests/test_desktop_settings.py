import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import json

from dem_bot.settings import Settings
from dem_bot.sheet_source import SheetSourceError


class SettingsTests(unittest.TestCase):
    def test_shared_client_accepts_empty_path_without_exposing_config(self):
        with (
            patch("dem_bot.settings.bundled_client", return_value=Path(__file__)),
            patch(
                "dem_bot.settings.client_path", return_value=Path(self.temp.name) / "client.json"
            ),
        ):
            (Path(self.temp.name) / "client.json").write_text("{}")
            self.assertIsNone(self.settings._validate("sheet", {}))
            self.assertTrue(self.settings.status()["shared_oauth"])
            self.assertNotIn("client_secret", json.dumps(self.settings.status()))

    def test_explicit_invalid_path_does_not_fall_back_to_shared_client(self):
        self.assertIsNotNone(self.settings._validate("sheet", {"oauth_path": "missing.json"}))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Settings(self.temp.name)

    def test_status_does_not_expose_credentials(self):
        (Path(self.temp.name) / "seatalk.json").write_text('{"secret":"private"}')
        result = self.settings.status()
        self.assertTrue(result["configured"]["seatalk"])
        self.assertNotIn("private", str(result))

    def test_rejects_unknown_action_and_concurrent_setup(self):
        self.assertFalse(self.settings.start("unknown", {})["ok"])
        self.settings.state["running"] = True
        self.assertFalse(self.settings.start("sheet", {})["ok"])

    def test_oauth_failure_redacted_and_job_released(self):
        self.settings.state["running"] = True
        with patch.object(self.settings, "_configure", side_effect=RuntimeError("secret-token")):
            self.settings._run("sheet", {})
        result = self.settings.status()
        self.assertFalse(result["running"])
        self.assertNotIn("secret-token", str(result))

    def test_sheet_failure_preserves_http_category_and_site_without_remote_body(self):
        self.settings.phase = "Kiểm tra quyền đọc Sheet VNDL và VNDB"
        for code in (400, 401, 403, 404, 429, 500, 503):
            with self.subTest(code=code):
                error = SheetSourceError("remote-body secret-token")
                error.code = code
                error.setup_site = "VNDB"
                with patch.object(self.settings, "_configure", side_effect=error):
                    self.settings._run("sheet", {})
                message = self.settings.status()["message"]
                self.assertIn(str(code), message)
                self.assertIn("Kho VNDB", message)
                self.assertNotIn("secret-token", message)

    def test_sheet_size_failure_is_not_reported_as_permission_denial(self):
        error = SheetSourceError("Tổng dữ liệu các tab vượt giới hạn dung lượng.")
        with patch.object(self.settings, "_configure", side_effect=error):
            self.settings._run("sheet", {})
        message = self.settings.status()["message"]
        self.assertIn("vượt giới hạn", message)
        self.assertIn("chưa đủ căn cứ", message)

    def test_unknown_sheet_error_does_not_expose_arbitrary_reason(self):
        with patch.object(
            self.settings, "_configure", side_effect=SheetSourceError("secret-token")
        ):
            self.settings._run("sheet", {})
        self.assertNotIn("secret-token", self.settings.status()["message"])

    def test_sheet_oauth_explicitly_selects_account_and_checks_candidate(self):
        client = Path(self.temp.name) / "client.json"
        client.write_text("{}")
        flow = Mock()
        flow.run_local_server.return_value.to_json.return_value = '{"candidate":true}'
        with (
            patch("dem_bot.settings.client_path", return_value=client),
            patch(
                "google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file",
                return_value=flow,
            ),
            patch("scripts.setup_sheet.configure") as configure,
        ):
            self.settings._configure("sheet", {})
        self.assertEqual(flow.run_local_server.call_args.kwargs["prompt"], "consent select_account")
        self.assertEqual(configure.call_args.kwargs["candidate_token"], {"candidate": True})

    def test_email_setup_uses_existing_workflow(self):
        values = dict(
            sheet_url="url",
            template_path="template",
            sender="sender",
            recipients=["recipient"],
            subject="subject",
        )
        with patch("scripts.setup_mail_report.configure") as configure:
            self.settings._configure("email", values)
        configure.assert_called_once_with(
            Path(self.temp.name), "url", "template", "sender", ["recipient"], "subject"
        )

    def test_bad_oauth_path_does_not_replace_configuration(self):
        config = Path(self.temp.name) / "bot.json"
        config.write_text('{"enabled":true}')
        self.settings._run("sheet", {"oauth_path": "missing-client.json"})
        self.assertEqual(config.read_text(), '{"enabled":true}')

    def test_missing_file_reports_actionable_error_before_start(self):
        result = self.settings.start("sheet", {"oauth_path": "missing.json"})
        self.assertFalse(result["ok"])
        self.assertIn("JSON", result["message"])
        self.assertFalse(self.settings.status()["running"])

    def test_write_access_requires_google_setup(self):
        result = self.settings.start("sheet_write", {})
        self.assertFalse(result["ok"])
        self.assertIn("Google Sheet", result["message"])

    def test_missing_native_dependency_is_actionable_and_redacted(self):
        self.settings.phase = "Nạp thành phần đăng nhập Google"
        with patch.object(
            self.settings, "_configure", side_effect=ImportError("private-path secret-token")
        ):
            self.settings._run("sheet", {})
        message = self.settings.status()["message"]
        self.assertIn("ImportError", message)
        self.assertIn("cập nhật", message)
        self.assertNotIn("private-path", message)
        self.assertNotIn("secret-token", message)
