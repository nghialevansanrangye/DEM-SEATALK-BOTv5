import tempfile
from pathlib import Path
import unittest
from dem_bot.mail_report import _fill_workbook
from dem_bot.source_settings import sheet_id, save, TEAM_SHEETS
from scripts.check_release_privacy import audit


class ReleasePrivacyTests(unittest.TestCase):
    def test_browser_profiles_are_never_release_assets(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("wms-browser-profile", ".wms-logged-out-test"):
                profile = Path(folder) / name
                profile.mkdir()
                (profile / "Local State").write_text("{}")
            self.assertEqual(len(audit(folder)), 2)

    def test_missing_or_empty_build_cannot_pass_privacy_check(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(audit(folder))
            self.assertTrue(audit(Path(folder) / "missing"))

    def test_shared_sheet_defaults_and_local_override(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(sheet_id(folder), TEAM_SHEETS["inventory_sheet_id"])
            save(folder, {"inventory_sheet_id": "test_workbook_identifier_12345"})
            self.assertEqual(sheet_id(folder), "test_workbook_identifier_12345")
            self.assertEqual(sheet_id(folder, "handover"), TEAM_SHEETS["handover_sheet_id"])

    def test_invalid_override_fails_without_falling_back(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "source-settings.json").write_text('{"inventory_sheet_id":"bad"}')
            with self.assertRaises(ValueError):
                sheet_id(folder)

    def test_private_token_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "gmail-token.json").write_text("{}")
            self.assertTrue(audit(folder))

    def test_shipped_template_clean_and_report_generation_works(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(audit(root / "templates"), [])
        content = (root / "templates/BBBG_template.xlsx").read_bytes()
        report, total, vndb, vndl = _fill_workbook(content, [("TEST-B", "TEST-L")])
        self.assertEqual((total, vndb, vndl), (1, 1, 1))
        self.assertTrue(report.startswith(b"PK"))
