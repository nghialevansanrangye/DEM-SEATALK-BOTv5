"""Direct API diagnostics retain owner scope, cancellation and safe reports."""

from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from dem_bot import wms_sessions
from dem_bot.wms_check import REPORT_FILE, WmsCheck


class Coordinator:
    def __init__(self):
        self.owner = "test-owner"
        self.site = "VNDL"
        self.closed = threading.Event()
        self.lock = threading.RLock()

    def _context(self):
        return self.site, "private-identity", "private-account"

    @contextmanager
    def scope(self, site):
        with self.lock:
            self.site = site
            yield


class WmsCheckTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.coordinator = Coordinator()
        self.check = WmsCheck(self.root, self.coordinator.owner, self.root)
        self.addCleanup(self.check.stop, 2)

    def test_checks_both_warehouses_in_owner_scope_and_saves_safe_report(self):
        seen = []

        def probe(site, transport):
            seen.append((site, wms_sessions.request_owner.get()))
            return {"retcode": 0}

        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(wms_sessions, "desktop_opener"),
            patch.object(wms_sessions, "probe_desktop", side_effect=probe),
        ):
            self.assertTrue(self.check.start(self.coordinator)["ok"])
            self.check._thread.join(3)
        self.assertFalse(self.check._thread.is_alive())
        self.assertEqual(seen, [("VNDB", "test-owner"), ("VNDL", "test-owner")])
        report = json.loads((self.root / REPORT_FILE).read_text(encoding="utf-8"))
        self.assertTrue(report["ok"])
        self.assertNotIn("private-", json.dumps(report))

    def test_failure_does_not_skip_other_warehouse_or_leak_remote_text(self):
        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(wms_sessions, "desktop_opener"),
            patch.object(
                wms_sessions,
                "probe_desktop",
                side_effect=[ValueError("SECRET_COOKIE"), {"retcode": 0}],
            ),
        ):
            self.check.start(self.coordinator)
            self.check._thread.join(3)
        state = self.check.status()
        self.assertFalse(state["ok"])
        self.assertEqual([item["ok"] for item in state["results"]], [False, True])
        self.assertNotIn("SECRET_COOKIE", json.dumps(state))

    def test_cancel_while_waiting_for_operation_lock(self):
        self.coordinator.lock.acquire()
        try:
            with patch.object(wms_sessions, "probe_desktop") as probe:
                self.check.start(self.coordinator)
                self.check.stop(2)
                probe.assert_not_called()
        finally:
            self.coordinator.lock.release()
        self.assertFalse(self.check.status()["ok"])

    def test_unconnected_diagnostic_is_saved_without_api(self):
        with patch.object(wms_sessions, "probe_desktop") as probe:
            result = self.check.record_connection_failure("Chưa kết nối API WMS.")
        probe.assert_not_called()
        self.assertEqual({r["stage"] for r in result["results"]}, {"direct_api"})

    def test_rejects_wrong_owner_or_closed_session(self):
        self.coordinator.owner = "another-owner"
        self.assertFalse(self.check.start(self.coordinator)["ok"])
        self.coordinator.owner = "test-owner"
        self.coordinator.closed.set()
        self.assertFalse(self.check.start(self.coordinator)["ok"])
