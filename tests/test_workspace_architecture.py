"""Composition and packaging contracts independent of the live desktop."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dem_tool.context import WorkspaceContext
from dem_tool import assets, wms_sessions


class WorkspaceArchitectureTests(unittest.TestCase):
    def test_two_contexts_have_separate_storage_and_revision_control(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first, second = [WorkspaceContext(root / name, root) for name in ("first", "second")]
            payload = {"site": "VNDL", "rows": [{"values": [""] * 43}], "draft_revision": None}
            first.repository.save_draft(payload, "user")
            self.assertEqual(len(first.repository.load_draft("VNDL", "user")["rows"]), 1)
            self.assertEqual(second.repository.load_draft("VNDL", "user")["rows"], [])
            with self.assertRaises(ValueError):
                first.repository.save_draft(payload, "user")

    def test_request_controller_scope_restores_owner_after_exception(self):
        first = SimpleNamespace(runtime=SimpleNamespace(owner="first"))
        second = SimpleNamespace(runtime=SimpleNamespace(owner="second"))
        with patch.object(wms_sessions.bot_wms_sessions, "status", side_effect=lambda owner: owner):
            with wms_sessions.controller_scope(first):
                self.assertEqual(wms_sessions.status(None), "first")
                with self.assertRaises(RuntimeError):
                    with wms_sessions.controller_scope(second):
                        self.assertEqual(wms_sessions.status(None), "second")
                        raise RuntimeError()
                self.assertEqual(wms_sessions.status(None), "first")

    def test_packaging_includes_every_served_resource_and_rejects_missing_schema(self):
        root = Path(__file__).resolve().parents[1]
        packaged = assets.packaged_assets(root)
        self.assertEqual({Path(path).name for path, _ in packaged}, assets.PUBLIC_ASSETS)
        self.assertIn("schema.json", assets.PUBLIC_ASSETS)
        self.assertIn("qc-state.js", assets.PUBLIC_ASSETS)
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(FileNotFoundError):
            assets.packaged_assets(Path(folder))

    def test_explicit_empty_context_never_borrows_legacy_controller(self):
        legacy = SimpleNamespace(runtime=SimpleNamespace(owner="legacy"))
        with patch.object(wms_sessions, "_controller", legacy):
            self.assertEqual(wms_sessions._owner(), "legacy")
            with wms_sessions.controller_scope(None), self.assertRaises(ValueError):
                wms_sessions._owner()
            self.assertEqual(wms_sessions._owner(), "legacy")
