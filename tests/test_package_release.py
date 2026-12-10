"""Even accidentally tracked private state cannot enter a release archive."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import zipfile

from scripts.package_release import build_archive, included


class PackageTests(unittest.TestCase):
    def test_dem_tool_sources_are_packaged_but_its_runtime_data_is_not(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "dem_tool/server.py"
            asset = root / "dem_tool/public/schema.json"
            private = root / "dem_tool/data/credentials.json"
            for path in (source, asset, private):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}")
            self.assertTrue(included(source, root))
            self.assertTrue(included(asset, root))
            self.assertFalse(included(private, root))

    def test_only_source_is_included_when_private_files_are_tracked(self):
        if shutil.which("git") is None:
            self.skipTest("Git is required to exercise release archive staging.")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            for name in (
                "app.py",
                "README.md",
                "dem_bot/seatalk.py",
                "CAU_HINH_NHAN_LENH_SEATALK.bat",
                "CAU_HINH_API.bat",
                "CAU_HINH_GUI_MAIL.bat",
                "public/bot.js",
                "dem_tool/server.py",
                "dem_tool/public/index.html",
                "dem_tool/public/schema.json",
                "dem_tool/data/credentials.json",
                "dem_bot/wms_manual.py",
                "dem_bot/direct_wms.py",
                "data/seatalk.json",
                "data/chrome-bridge.json",
                "data/chrome-extension/manifest.json",
                "data/google-sheet-token.json",
                "data/bot.sqlite3",
                "public/credentials.py",
                "dem_bot/access_token.py",
                "scripts/private.json",
                ".env",
                "private.txt",
                "dem_bot/__pycache__/unsafe.py",
            ):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("test source or private fixture")
            untracked = root / "dem_bot/untracked.py"
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            untracked.write_text("not staged")
            output = root / "dist/release.zip"
            build_archive(output, root)
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(
                    set(archive.namelist()),
                    {
                        "DEM-SEATALK-BOT/app.py",
                        "DEM-SEATALK-BOT/README.md",
                        "DEM-SEATALK-BOT/dem_bot/seatalk.py",
                        "DEM-SEATALK-BOT/CAU_HINH_NHAN_LENH_SEATALK.bat",
                        "DEM-SEATALK-BOT/CAU_HINH_API.bat",
                        "DEM-SEATALK-BOT/CAU_HINH_GUI_MAIL.bat",
                        "DEM-SEATALK-BOT/public/bot.js",
                        "DEM-SEATALK-BOT/dem_tool/server.py",
                        "DEM-SEATALK-BOT/dem_tool/public/index.html",
                        "DEM-SEATALK-BOT/dem_tool/public/schema.json",
                        "DEM-SEATALK-BOT/dem_bot/wms_manual.py",
                        "DEM-SEATALK-BOT/dem_bot/direct_wms.py",
                    },
                )


if __name__ == "__main__":
    unittest.main()
