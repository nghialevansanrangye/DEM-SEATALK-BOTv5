"""Shared login serializes warehouse jobs without mixing owners or site data."""

from contextlib import closing
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from dem_bot import reconcile_bot as bot, wms_sessions
from dem_bot.services import BotServices
from dem_bot.sheet_source import SheetSnapshot, SheetTab


class SharedLogin:
    def __init__(self, fail_site=None):
        self.ready = True
        self.closed = threading.Event()
        self.account = "123"
        self.active = None
        self.events = []
        self.fail_site = fail_site

    @contextmanager
    def scope(self, site):
        if self.active is not None:
            raise AssertionError("Overlapping warehouse work")
        self.events.append(("enter", site, wms_sessions.request_owner.get()))
        if site == self.fail_site:
            self.events.append(("failed", site))
            raise ValueError("Private remote failure must not escape")
        self.active = site
        try:
            yield
        finally:
            self.events.append(("exit", site))
            self.active = None


class ParallelLogin(SharedLogin):
    parallel_sites = True

    def __init__(self):
        super().__init__()
        self.barrier = threading.Barrier(2)
        self.entered = []

    @contextmanager
    def scope(self, site):
        self.entered.append((site, wms_sessions.request_owner.get()))
        self.barrier.wait(timeout=5)
        yield


class SharedSessionIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.db = self.directory / "bot.sqlite3"
        self.owner = "shared-login-test"
        (self.directory / "bot.json").write_text(
            json.dumps({"enabled": True, "private_sheet": True, "daily_sites": ["VNDB", "VNDL"]})
        )
        self.worker = bot.Worker(self.db, self.directory, 50000, 1024 * 1024)
        self.login = SharedLogin()
        wms_sessions.register_warehouse_session(self.owner, self.login)
        self.addCleanup(wms_sessions.unregister_warehouse_session, self.owner, self.login)
        self.service = BotServices(self.db, self.directory, self.owner, 50000, 1024 * 1024)

    def enqueue_both(self):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            bot.enqueue(cx, self.owner, "VNDB", now=0)
            bot.enqueue(cx, self.owner, "VNDL", now=1)

    def snapshot(self, config, directory, budget, site, **kwargs):
        self.assertEqual(self.login.active, site)
        location = site + "-DWH-01-01-11-01"
        return SheetSnapshot(
            (
                SheetTab(
                    site + " - Dame BF", [["Sku", "Location_id", "WMS Qty"], ["001", location, "2"]]
                ),
            )
        )

    def inventory(self, directory, site, month, zones, max_rows, **kwargs):
        self.assertEqual(self.login.active, site)
        self.assertEqual(wms_sessions.request_owner.get(), self.owner)
        return [{"sku": "001", "location": site + "-DWH-01-01-11-01", "quantity": 2}]

    def test_daily_jobs_use_one_login_sequentially_and_send_separate_reports(self):
        self.enqueue_both()
        with (
            patch.object(bot, "current_month", return_value=11),
            patch.object(wms_sessions, "credentials") as credentials,
            patch.object(bot, "read_sheets", side_effect=self.snapshot),
            patch.object(bot.onhand_report, "fetch", side_effect=self.inventory),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
            self.worker.tick(now=61)
            self.worker.tick(now=62)
        self.assertEqual(credentials.call_count, 2)
        self.assertEqual(send.call_count, 2)
        messages = {call.args[1]: call.args[2] for call in send.call_args_list}
        self.assertEqual(set(messages), {"DEM đối chiếu VNDB", "DEM đối chiếu VNDL"})
        self.assertIn("Khớp: 1 SKU", messages["DEM đối chiếu VNDB"])
        self.assertIn("Khớp: 1 SKU", messages["DEM đối chiếu VNDL"])
        self.assertEqual(
            self.login.events,
            [
                ("enter", "VNDB", self.owner),
                ("exit", "VNDB"),
                ("enter", "VNDL", self.owner),
                ("exit", "VNDL"),
            ],
        )
        self.assertIsNone(wms_sessions.request_owner.get())
        self.assertIsNone(self.login.active)
        jobs = bot.status(self.db, self.owner)
        jobs_by_site = {job["site"]: job for job in jobs}
        self.assertEqual(
            {job["site"]: job["state"] for job in jobs}, {"VNDB": "sent", "VNDL": "sent"}
        )
        self.assertEqual(len({job["report_file"] for job in jobs}), 2)
        self.assertTrue(jobs_by_site["VNDB"]["report_file"].startswith("VNDB-"))
        self.assertTrue(jobs_by_site["VNDL"]["report_file"].startswith("VNDL-"))

    def test_daily_jobs_run_both_independent_warehouses_concurrently(self):
        parallel = ParallelLogin()
        wms_sessions.register_warehouse_session(self.owner, parallel)
        self.addCleanup(wms_sessions.unregister_warehouse_session, self.owner, parallel)
        self.enqueue_both()

        def snapshot(config, directory, budget, site, **kwargs):
            location = site + "-DWH-01-01-11-01"
            return SheetSnapshot(
                (
                    SheetTab(
                        site + " - Dame BF",
                        [["Sku", "Location_id", "WMS Qty"], ["001", location, "2"]],
                    ),
                )
            )

        def inventory(directory, site, month, zones, max_rows, **kwargs):
            self.assertEqual(wms_sessions.request_owner.get(), self.owner)
            return [{"sku": "001", "location": site + "-DWH-01-01-11-01", "quantity": 2}]

        with (
            patch.object(bot, "current_month", return_value=11),
            patch.object(wms_sessions, "credentials"),
            patch.object(bot, "read_sheets", side_effect=snapshot),
            patch.object(bot.onhand_report, "fetch", side_effect=inventory),
            patch.object(bot.seatalk, "send_notification", return_value=True),
        ):
            self.worker.tick(now=60)
            self.worker.tick(now=61)
        self.assertEqual(set(parallel.entered), {("VNDB", self.owner), ("VNDL", self.owner)})
        self.assertEqual(
            {job["site"]: job["state"] for job in bot.status(self.db, self.owner)},
            {"VNDB": "sent", "VNDL": "sent"},
        )

    def test_first_warehouse_switch_failure_does_not_skip_second_job(self):
        self.login.fail_site = "VNDB"
        self.enqueue_both()
        with (
            patch.object(bot, "current_month", return_value=11),
            patch.object(wms_sessions, "credentials"),
            patch.object(bot, "read_sheets", side_effect=self.snapshot) as read,
            patch.object(bot.onhand_report, "fetch", side_effect=self.inventory),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
            self.worker.tick(now=61)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(read.call_args.args[3], "VNDL")
        self.assertEqual(send.call_count, 2)
        messages = {call.args[1]: call.args[2] for call in send.call_args_list}
        self.assertEqual(set(messages), {"DEM chưa đối chiếu được VNDB", "DEM đối chiếu VNDL"})
        self.assertIn("Phiên WMS", messages["DEM chưa đối chiếu được VNDB"])
        self.assertIn("Khớp: 1 SKU", messages["DEM đối chiếu VNDL"])
        self.assertNotIn("Private remote", " ".join(messages.values()))
        jobs = {job["site"]: job for job in bot.status(self.db, self.owner)}
        self.assertEqual(jobs["VNDB"]["state"], "error")
        self.assertEqual(jobs["VNDL"]["state"], "sent")
        self.assertIsNone(wms_sessions.request_owner.get())

    def test_local_commands_share_scope_and_release_it_after_failed_lookup(self):
        location = "VNDL-DWH-01-01-11-01"

        def search(site, *args, **kwargs):
            self.assertEqual(self.login.active, "VNDL")
            self.assertEqual(wms_sessions.request_owner.get(), self.owner)
            raise ValueError("Private cookie URL")

        with (
            patch.object(wms_sessions, "credentials"),
            patch("dem_bot.services.wms_search.search", side_effect=search),
        ):
            failed = self.service.execute("check loc " + location)
            queued = self.service.execute("đối chiếu VNDB")
        self.assertFalse(failed["ok"])
        self.assertNotIn("Private cookie", json.dumps(failed))
        self.assertTrue(queued["ok"])
        self.assertEqual(
            self.login.events,
            [
                ("enter", "VNDL", self.owner),
                ("exit", "VNDL"),
                ("enter", "VNDB", self.owner),
                ("exit", "VNDB"),
            ],
        )
        self.assertIsNone(self.login.active)
        self.assertIsNone(wms_sessions.request_owner.get())

    def test_help_status_and_another_owner_do_not_activate_shared_login(self):
        for command in ("help", "trạng thái"):
            self.assertTrue(self.service.execute(command)["ok"])
        other = BotServices(self.db, self.directory, "another-owner", 50000, 1024 * 1024)
        with patch.object(wms_sessions, "credentials", side_effect=ValueError("No session")):
            result = other.execute("đối chiếu VNDB")
        self.assertFalse(result["ok"])
        self.assertEqual(self.login.events, [])
        self.assertIsNone(wms_sessions.request_owner.get())

    def test_unregister_old_provider_cannot_remove_new_login(self):
        replacement = SharedLogin()
        wms_sessions.register_warehouse_session(self.owner, replacement)
        self.addCleanup(wms_sessions.unregister_warehouse_session, self.owner, replacement)
        wms_sessions.unregister_warehouse_session(self.owner, self.login)
        token = wms_sessions.request_owner.set(self.owner)
        try:
            with wms_sessions.warehouse_scope("VNDB"):
                self.assertEqual(replacement.active, "VNDB")
        finally:
            wms_sessions.request_owner.reset(token)
        self.assertEqual(self.login.events, [])
        self.assertEqual(replacement.events, [("enter", "VNDB", self.owner), ("exit", "VNDB")])


if __name__ == "__main__":
    unittest.main()
