"""Configuration migration copies an explicit allowlist without overwriting."""

import json
from pathlib import Path
import tempfile
import unittest

from scripts.migrate_config import migrate


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "old"
        self.destination = self.root / "new"
        self.source.mkdir()

    def test_copies_only_configuration_and_never_mail_database_or_profiles(self):
        for name in ("seatalk.json", "google-sheet-token.json", "mail-bot.json", "bot.json"):
            (self.source / name).write_text(json.dumps({"test": name}))
        (self.source / "app.sqlite3").write_bytes(b"inventory")
        (self.source / "webview-profile").mkdir()
        copied, skipped = migrate(self.source, self.destination)
        self.assertEqual(set(copied), {"seatalk.json", "google-sheet-token.json"})
        self.assertEqual(skipped, [])
        self.assertEqual(set(path.name for path in self.destination.iterdir()), set(copied))

    def test_existing_destination_is_preserved_even_on_repeated_import(self):
        (self.source / "seatalk.json").write_text('{"app_id":"old"}')
        self.destination.mkdir()
        path = self.destination / "seatalk.json"
        path.write_text('{"app_id":"current"}')
        copied, skipped = migrate(self.source, self.destination)
        self.assertEqual(copied, [])
        self.assertIn("seatalk.json", skipped)
        self.assertEqual(path.read_text(), '{"app_id":"current"}')

    def test_symlink_and_invalid_json_are_rejected_without_partial_output(self):
        other = self.root / "private.json"
        other.write_text('{"test":1}')
        path = self.source / "seatalk.json"
        try:
            path.symlink_to(other)
        except OSError:
            self.skipTest("Symlink unavailable")
        with self.assertRaises(ValueError):
            migrate(self.source, self.destination)
        self.assertEqual(list(self.destination.iterdir()), [])
        path.unlink()
        path.write_text('["wrong shape"]')
        with self.assertRaises(ValueError):
            migrate(self.source, self.destination)
        self.assertEqual(list(self.destination.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
