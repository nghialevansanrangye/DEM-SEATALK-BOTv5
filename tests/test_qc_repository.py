"""Restart, concurrency and reservation contracts without WMS calls."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dem_bot import qc_repository as repo, ri_qc
from dem_bot.commands import CommandError


def draft_fixture():
    return {
        "id": "draft1",
        "site": "VNDL",
        "state": "draft",
        "orders": {
            "SPX1": {
                "task": "TASK1",
                "asn": "ASN1",
                "scan_token": "first",
                "skus": {"1_2": {"qty": 2}},
                "entries": [],
            }
        },
    }


class QcRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "bot.sqlite3"
        self.cx = sqlite3.connect(self.db)
        self.addCleanup(self.cx.close)
        repo.initialize(self.cx)
        self.store = repo.QcRepository(self.cx, "local", "desktop")
        self.draft, self.raw = self.store.save(draft_fixture(), None)
        self.key = repo.scan_key(self.draft, "SPX1", "1_2")

    def payload(self, **changes):
        return dict(
            draft_id="draft1",
            site="VNDL",
            checked={self.key: 2},
            good="RIB1",
            dame="RIB2",
            scanOrder="SPX1",
            scan_revision=0,
            **changes,
        )

    def test_confirmations_and_baskets_survive_new_connection_and_origin(self):
        ri_qc.save_scan_state(self.db, "local", self.payload())
        with closing(sqlite3.connect(self.db)) as new_connection:
            recovered = json.loads(repo.QcRepository(new_connection, "local", "desktop").read_raw())
        self.assertEqual(recovered["scan_state"]["checked"][self.key], 2)
        self.assertEqual(recovered["scan_state"]["good"], "RIB1")
        repo.validate_confirmations(recovered)

    def test_stale_window_wrong_actor_and_invalid_quantities_do_not_overwrite(self):
        saved = self.store.save_scan_state(self.payload())
        with self.assertRaises(CommandError):
            self.store.save_scan_state({**self.payload(), "checked": {self.key: 1}})
        with self.assertRaises(CommandError):
            repo.QcRepository(self.cx, "local", "other").save_scan_state(self.payload())
        for qty in (-1, 3, True, "2"):
            payload = self.payload()
            payload.update(scan_revision=1, checked={self.key: qty})
            with self.subTest(qty=qty), self.assertRaises(CommandError):
                self.store.save_scan_state(payload)
        self.assertEqual(json.loads(self.store.read_raw()), saved)

    def test_delete_readd_same_task_cannot_reuse_old_confirmation(self):
        saved = self.store.save_scan_state(self.payload())
        raw = self.store.read_raw()
        order = saved["orders"].pop("SPX1")
        cleared, raw = self.store.save(saved, raw)
        self.assertFalse(cleared["scan_state"]["checked"])
        self.assertIsNone(cleared["scan_state"]["scanOrder"])
        order["scan_token"] = "second"
        cleared["orders"]["SPX1"] = order
        new, raw = self.store.save(cleared, raw)
        with self.assertRaises(CommandError):
            repo.validate_confirmations(new)
        with self.assertRaises(CommandError):
            self.store.save_scan_state({**self.payload(), "scan_revision": 1})

    def test_worker_preserves_inspection_and_orders_added_while_running(self):
        worker = deepcopy(self.draft)
        worker["state"] = "running"
        worker["running_orders"] = ["SPX1"]
        scanned = self.store.save_scan_state(self.payload())
        scanned["orders"]["SPX2"] = {
            "task": "TASK2",
            "asn": "ASN2",
            "skus": {"3_4": {"qty": 1}},
            "entries": [],
        }
        self.store.save(scanned, self.store.read_raw())
        worker["orders"]["SPX1"]["done"] = True
        worker["state"] = "done"
        merged, _ = self.store.save(worker, self.raw, run_order_ids={"SPX1"})
        self.assertIn("SPX2", merged["orders"])
        self.assertEqual(merged["scan_state"]["checked"][self.key], 2)
        self.assertEqual(merged["state"], "draft")

    def test_clear_releases_only_tasks_with_no_write_receipt(self):
        for receipt in (False, True):
            with self.subTest(receipt=receipt):
                with self.cx:
                    self.cx.execute(
                        "INSERT OR REPLACE INTO ri_qc_drafts VALUES(?,?,?)",
                        ("local", "desktop", self.raw),
                    )
                    self.cx.execute(
                        "INSERT OR REPLACE INTO ri_qc_reservations VALUES(?,?,?)",
                        ("VNDL", "TASK1", "draft1"),
                    )
                    if receipt:
                        self.cx.execute(
                            "INSERT INTO ri_qc_receipts VALUES(?,?,?,NULL)",
                            ("VNDL", "TASK1/qc/1_2/good", "{}"),
                        )
                self.store.clear(self.raw)
                count = self.cx.execute("SELECT count(*) FROM ri_qc_reservations").fetchone()[0]
                self.assertEqual(count, int(receipt))

    def test_incomplete_inspection_is_blocked_before_wms(self):
        partial = self.payload()
        partial["checked"][self.key] = 1
        draft = self.store.save_scan_state(partial)
        with self.assertRaises(CommandError):
            repo.validate_confirmations(draft)

    def interrupted_draft(self):
        saved = self.store.save_scan_state(self.payload())
        saved["state"] = "running"
        saved["running_orders"] = ["SPX1"]
        saved["orders"]["SPX1"]["completed_stages"] = ["qc"]
        saved, _ = self.store.save(saved, self.store.read_raw())
        with self.cx:
            self.cx.execute(
                "INSERT INTO ri_qc_receipts VALUES(?,?,?,NULL)",
                ("VNDL", "TASK1/receiving/1_2", "{}"),
            )
        return saved

    def test_status_recovers_interrupted_run_in_database_before_basket_change(self):
        before = self.interrupted_draft()
        result = ri_qc.execute(self.db, "local", SimpleNamespace(command_id="qc.status"))
        stored = json.loads(self.store.read_raw())
        self.assertEqual(stored, result["data"]["qc_draft"])
        self.assertNotIn("running_orders", stored)
        self.assertEqual(stored["state"], "paused")
        self.assertEqual(stored["scan_state"], before["scan_state"])
        self.assertEqual(stored["orders"], before["orders"])
        updated = ri_qc.save_scan_state(
            self.db, "local", {**self.payload(), "scan_revision": 1, "good": "RIBNEW"}
        )
        self.assertEqual(updated["data"]["qc_draft"]["scan_state"]["good"], "RIBNEW")
        self.assertEqual(self.cx.execute("SELECT count(*) FROM ri_qc_receipts").fetchone()[0], 1)

    def test_scan_save_recovers_interrupted_run_without_prior_status_request(self):
        self.interrupted_draft()
        result = ri_qc.save_scan_state(
            self.db, "local", {**self.payload(), "scan_revision": 1, "good": "RIBNEW"}
        )
        self.assertNotIn("running_orders", result["data"]["qc_draft"])
        self.assertEqual(result["data"]["qc_draft"]["state"], "paused")

    def test_live_worker_ownership_is_never_cleared_by_status_or_scan_save(self):
        self.interrupted_draft()
        raw = self.store.read_raw()
        with patch.dict(ri_qc._RUNS, {("local", "desktop"): threading.Event()}):
            result = ri_qc.execute(self.db, "local", SimpleNamespace(command_id="qc.status"))
            self.assertEqual(result["data"]["qc_draft"]["running_orders"], ["SPX1"])
            with self.assertRaises(CommandError):
                ri_qc.save_scan_state(
                    self.db, "local", {**self.payload(), "scan_revision": 1, "good": "RIBNEW"}
                )
        self.assertEqual(self.store.read_raw(), raw)

    def test_lost_save_response_can_replay_exact_snapshot_without_new_write(self):
        first = self.store.save_scan_state(self.payload())
        raw = self.store.read_raw()
        replay = self.store.save_scan_state(self.payload())
        self.assertEqual(replay, first)
        self.assertEqual(self.store.read_raw(), raw)
        with self.assertRaises(CommandError):
            self.store.save_scan_state({**self.payload(), "checked": {self.key: 1}})
