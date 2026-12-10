"""Source setup activates only a complete set of readable warehouses."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from scripts import setup_sheet
from dem_bot.sheet_source import SheetSourceError


class SheetSetupTests(unittest.TestCase):
    def test_second_site_failure_identified_and_original_account_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            token = Path(directory) / "google-sheet-token.json"
            token.write_text('{"account":"old"}')
            config = Path(directory) / "bot.json"
            config.write_text('{"enabled":false}')
            error = SheetSourceError("Không tải được dữ liệu Google Sheets.")
            error.code = 403
            with self.assertRaises(SheetSourceError) as caught:
                setup_sheet.configure(
                    directory,
                    True,
                    ["VNDL", "VNDB"],
                    Mock(side_effect=[None, error]),
                    candidate_token={"account": "new"},
                )
            self.assertEqual(caught.exception.setup_site, "VNDB")
            self.assertEqual(caught.exception.code, 403)
            self.assertEqual(json.loads(token.read_text()), {"account": "old"})
            self.assertEqual(json.loads(config.read_text()), {"enabled": False})

    def test_new_oauth_account_without_sheet_access_does_not_replace_saved_token(self):
        with tempfile.TemporaryDirectory() as directory:
            token = Path(directory) / "google-sheet-token.json"
            token.write_text('{"account":"old"}')
            reader = Mock(side_effect=ValueError("access denied"))
            with self.assertRaises(ValueError):
                setup_sheet.configure(
                    directory, True, ["VNDB"], reader, candidate_token={"account": "new"}
                )
            self.assertEqual(json.loads(token.read_text()), {"account": "old"})
            self.assertFalse((Path(directory) / "bot.json").exists())

    def test_new_token_is_activated_only_after_candidate_read_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:

            def read(config, candidate_dir, budget, site):
                self.assertNotEqual(candidate_dir, Path(directory))
                token = candidate_dir / "google-sheet-token.json"
                self.assertEqual(json.loads(token.read_text()), {"account": "new"})
                token.write_text('{"account":"refreshed"}')

            setup_sheet.configure(
                directory, True, ["VNDB"], read, candidate_token={"account": "new"}
            )
            saved = Path(directory) / "google-sheet-token.json"
            self.assertEqual(json.loads(saved.read_text()), {"account": "refreshed"})

    def test_reads_selected_warehouse_before_saving_command_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            reader = Mock()
            config = setup_sheet.configure(directory, True, ["VNDB"], reader)
            self.assertEqual(config["sites"], ["VNDB"])
            self.assertEqual([call.args[3] for call in reader.call_args_list], ["VNDB"])
            saved = json.loads((Path(directory) / "bot.json").read_text())
            self.assertEqual(saved, config)
            self.assertNotIn("email", saved)

    def test_unreadable_site_does_not_replace_previous_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bot.json"
            path.write_text('{"enabled":false}')
            reader = Mock(side_effect=ValueError("private service failure"))
            with self.assertRaises(ValueError):
                setup_sheet.configure(directory, True, ["VNDB"], reader)
            self.assertEqual(path.read_text(), '{"enabled":false}')

    def test_multiple_or_duplicate_sites_are_rejected_before_reads_and_preserve_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bot.json"
            path.write_text('{"enabled":false}')
            for sites in (["VNDB", "VNDB"],):
                reader = Mock()
                with self.assertRaises(ValueError):
                    setup_sheet.configure(directory, True, sites, reader)
                reader.assert_not_called()
                self.assertEqual(path.read_text(), '{"enabled":false}')

    def test_invalid_site_has_no_reads_or_configuration_side_effects(self):
        with tempfile.TemporaryDirectory() as directory:
            reader = Mock()
            with self.assertRaises(ValueError):
                setup_sheet.configure(directory, True, ["INVALID"], reader)
            reader.assert_not_called()
            self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
