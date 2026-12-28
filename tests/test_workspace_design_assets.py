"""Ensure the design loads over HTTP, not just from file previews."""
from pathlib import Path
import unittest

from dem_tool.assets import PUBLIC_ASSETS


class WorkspaceDesignAssetsTests(unittest.TestCase):
    def test_design_resources_are_served_and_referenced(self):
        public = Path(__file__).resolve().parents[1] / "dem_tool" / "public"
        html = (public / "index.html").read_text(encoding="utf-8")
        for name in ("workspace-design.js", "workspace-design.css"):
            with self.subTest(name=name):
                self.assertIn(name, PUBLIC_ASSETS)
                self.assertTrue((public / name).is_file())
                self.assertIn('/' + name + '?', html)
