"""Both warehouses finish before separate, non-retried SeaTalk deliveries."""

from contextlib import closing
import csv
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from dem_bot import reconcile_bot as bot, wms_sessions
from dem_bot.sheet_source import SheetSnapshot, SheetTab


class CombinedReportsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root / "bot.sqlite3"
        (self.root / "bot.json").write_text(
            json.dumps({"enabled": True, "private_sheet": True, "daily_sites": ["VNDB", "VNDL"]})
        )
        self.worker = bot.Worker(self.db, self.root, 50000, 1024 * 1024)
        for context in (
            patch.object(bot, "current_month", return_value=11),
            patch.object(wms_sessions, "credentials"),
        ):
            context.start()
            self.addCleanup(context.stop)

    def enqueue(self, owner="alice", now=0):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            for site in ("VNDB", "VNDL"):
                bot.enqueue(cx, owner, site, now=now)

    def snapshot(self, config, directory, budget, site, **kwargs):
        rows = [["Sku", "Location_id", "WMS Qty"]]
        if site == "VNDB":
            rows += [
                ["MATCH", site + "-DWH-01-01-11-01", "2"],
                ["MISSING-WMS", site + "-DWH-01-01-11-02", "1"],
            ]
        else:
            rows += [["QUANTITY", site + "-DWH-01-01-11-01", "2"]]
        return SheetSnapshot((SheetTab(site + " - Dame BF", rows),))

    def inventory(self, site, *args, **kwargs):
        if site == "VNDB":
            return [
                {"sku": "MATCH", "location": site + "-DWH-01-01-11-01", "quantity": 2},
                {"sku": "ONLY-WMS", "location": site + "-DWH-01-01-11-03", "quantity": 3},
            ]
        return [{"sku": "QUANTITY", "location": site + "-DWH-01-01-11-01", "quantity": 3}]

    def report_rows(self, job):
        contents = (self.root / "reports" / job["report_file"]).read_text(encoding="utf-8-sig")
        return [row for row in csv.reader(io.StringIO(contents)) if row]

    def test_send_waits_for_both_and_delivers_separate_reports_and_csvs(self):
        self.enqueue()
        fetched = []

        def fetch(directory, site, *args, **kwargs):
            fetched.append(site)
            self.assertFalse(send.called, "Must not notify before both warehouse reads finish")
            return self.inventory(site, *args, **kwargs)

        with (
            patch.object(bot, "read_sheets", side_effect=self.snapshot),
            patch.object(bot.onhand_report, "fetch", side_effect=fetch),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
            self.worker.tick(now=61)
        self.assertEqual(fetched, ["VNDB", "VNDL"])
        self.assertEqual(send.call_count, 2)
        self.assertEqual(
            [call.args[1] for call in send.call_args_list],
            ["DEM đối chiếu VNDL", "DEM đối chiếu VNDB"],
        )
        messages = {call.args[1]: call.args[2] for call in send.call_args_list}
        self.assertEqual(set(messages), {"DEM đối chiếu VNDB", "DEM đối chiếu VNDL"})
        self.assertIn("Khớp: 1 SKU", messages["DEM đối chiếu VNDB"])
        self.assertIn(
            "ONLY-WMS\nSheet 0 / WMS 3 - Chỉ có trên WMS\n• VNDB-DWH-01-01-11-03",
            messages["DEM đối chiếu VNDB"],
        )
        self.assertNotIn("VNDL", messages["DEM đối chiếu VNDB"])
        self.assertIn("Lệch Qty: 1 SKU", messages["DEM đối chiếu VNDL"])
        self.assertIn(
            "QUANTITY\nSheet 2 / WMS 3 - Lệch số lượng\n• VNDL-DWH-01-01-11-01",
            messages["DEM đối chiếu VNDL"],
        )
        self.assertNotIn("VNDB", messages["DEM đối chiếu VNDL"])
        jobs = bot.status(self.db, "alice")
        self.assertEqual({job["state"] for job in jobs}, {"sent"})
        self.assertEqual(len({job["report_file"] for job in jobs}), 2)
        for job in jobs:
            rows = self.report_rows(job)
            self.assertEqual(rows[0], ["SKU", "Location", "Qty file", "Qty WMS"])
            self.assertTrue(all(row[1].startswith(job["site"] + "-") for row in rows[1:]))
        self.assertEqual(
            len(self.report_rows(next(job for job in jobs if job["site"] == "VNDB"))), 3
        )
        self.assertEqual(
            len(self.report_rows(next(job for job in jobs if job["site"] == "VNDL"))), 2
        )
        self.assertIsNone(wms_sessions.request_owner.get())

    def test_one_failed_warehouse_has_its_own_message_and_other_succeeds(self):
        self.enqueue()

        def read(config, directory, budget, site, **kwargs):
            if site == "VNDB":
                raise ValueError("private-url-and-cookie")
            return self.snapshot(config, directory, budget, site)

        with (
            patch.object(bot, "read_sheets", side_effect=read),
            patch.object(
                bot.onhand_report,
                "fetch",
                side_effect=lambda directory, site, *args, **kwargs: self.inventory(
                    site, *args, **kwargs
                ),
            ) as fetch,
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(fetch.call_count, 1)
        messages = {call.args[1]: call.args[2] for call in send.call_args_list}
        self.assertEqual(set(messages), {"DEM chưa đối chiếu được VNDB", "DEM đối chiếu VNDL"})
        self.assertNotIn("private-url-and-cookie", messages["DEM chưa đối chiếu được VNDB"])
        self.assertIn(
            "QUANTITY\nSheet 2 / WMS 3 - Lệch số lượng\n• VNDL-", messages["DEM đối chiếu VNDL"]
        )
        self.assertIn("Lệch Qty: 1 SKU", messages["DEM đối chiếu VNDL"])
        self.assertNotIn("VNDB", messages["DEM đối chiếu VNDL"])
        jobs = {job["site"]: job for job in bot.status(self.db, "alice")}
        self.assertEqual(jobs["VNDB"]["state"], "error")
        self.assertEqual(jobs["VNDL"]["state"], "sent")
        rows = self.report_rows(jobs["VNDL"])
        self.assertTrue(all(row[1].startswith("VNDL-") for row in rows[1:]))

    def test_both_fail_send_separate_error_messages_without_csv(self):
        self.enqueue()
        with (
            patch.object(bot, "read_sheets", side_effect=ValueError("private-data")),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
            self.worker.tick(now=61)
        self.assertEqual(send.call_count, 2)
        messages = {call.args[1]: call.args[2] for call in send.call_args_list}
        self.assertEqual(
            set(messages),
            {"DEM chưa đối chiếu được VNDB", "DEM chưa đối chiếu được VNDL"},
        )
        self.assertNotIn("VNDL", messages["DEM chưa đối chiếu được VNDB"])
        self.assertNotIn("VNDB", messages["DEM chưa đối chiếu được VNDL"])
        self.assertNotIn("private-data", "".join(messages.values()))
        jobs = bot.status(self.db, "alice")
        self.assertEqual({job["state"] for job in jobs}, {"error"})
        self.assertFalse(any(job["report_file"] for job in jobs))

    def test_uncertain_separate_deliveries_do_not_automatically_resend(self):
        self.enqueue()
        with (
            patch.object(bot, "read_sheets", side_effect=self.snapshot),
            patch.object(
                bot.onhand_report,
                "fetch",
                side_effect=lambda directory, site, *args, **kwargs: self.inventory(
                    site, *args, **kwargs
                ),
            ),
            patch.object(
                bot.seatalk, "send_notification", side_effect=TimeoutError("private")
            ) as send,
        ):
            self.worker.tick(now=60)
            self.worker.tick(now=61)
            replacement = bot.Worker(self.db, self.root, 50000, 1024 * 1024)
            replacement.tick(now=62)
        self.assertEqual(send.call_count, 2)
        jobs = bot.status(self.db, "alice")
        self.assertEqual({job["state"] for job in jobs}, {"error"})
        self.assertTrue(all("private" not in job["detail"] for job in jobs))

    def test_new_generation_suppresses_whole_batch_then_requeues_unchanged_member(self):
        self.enqueue()

        def supersede(config, directory, budget, site, **kwargs):
            with closing(sqlite3.connect(self.db)) as cx, cx:
                bot.enqueue(cx, "alice", "VNDB", now=61)
            return self.snapshot(config, directory, budget, site)

        with (
            patch.object(bot, "read_sheets", side_effect=supersede),
            patch.object(
                bot.onhand_report,
                "fetch",
                side_effect=lambda directory, site, *args, **kwargs: self.inventory(
                    site, *args, **kwargs
                ),
            ),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
        send.assert_not_called()
        jobs = bot.status(self.db, "alice")
        self.assertEqual({job["state"] for job in jobs}, {"pending"})
        self.assertTrue(all(job["due"] >= 61 for job in jobs))
        with (
            patch.object(bot, "read_sheets", side_effect=self.snapshot),
            patch.object(
                bot.onhand_report,
                "fetch",
                side_effect=lambda directory, site, *args, **kwargs: self.inventory(
                    site, *args, **kwargs
                ),
            ),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=61)
        self.assertEqual(send.call_count, 2)
        self.assertEqual({job["state"] for job in bot.status(self.db, "alice")}, {"sent"})

    def test_due_jobs_from_different_owners_are_never_in_same_notification(self):
        self.enqueue("alice", now=0)
        self.enqueue("bob", now=40)
        sent_owners = []

        def send(*args):
            sent_owners.append(wms_sessions.request_owner.get())
            return True

        with (
            patch.object(bot, "read_sheets", side_effect=self.snapshot),
            patch.object(
                bot.onhand_report,
                "fetch",
                side_effect=lambda directory, site, *args, **kwargs: self.inventory(
                    site, *args, **kwargs
                ),
            ),
            patch.object(bot.seatalk, "send_notification", side_effect=send),
        ):
            self.worker.tick(now=60)
            self.assertEqual({job["state"] for job in bot.status(self.db, "bob")}, {"pending"})
            self.worker.tick(now=61)
        self.assertEqual(sent_owners, ["alice", "alice", "bob", "bob"])
        self.assertIsNone(wms_sessions.request_owner.get())

    def test_stop_during_last_warehouse_suppresses_separate_notifications(self):
        self.enqueue()

        def fetch(directory, site, *args, **kwargs):
            if site == "VNDL":
                self.worker.stop_event.set()
            return self.inventory(site, *args, **kwargs)

        with (
            patch.object(bot, "read_sheets", side_effect=self.snapshot),
            patch.object(bot.onhand_report, "fetch", side_effect=fetch),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
        send.assert_not_called()
        self.assertIsNone(wms_sessions.request_owner.get())

    def test_accepted_notification_remains_sent_when_shutdown_starts_during_send(self):
        self.enqueue()

        def accepted(*args):
            self.worker.stop_event.set()
            return True

        with (
            patch.object(bot, "read_sheets", side_effect=self.snapshot),
            patch.object(
                bot.onhand_report,
                "fetch",
                side_effect=lambda directory, site, *args, **kwargs: self.inventory(
                    site, *args, **kwargs
                ),
            ),
            patch.object(bot.seatalk, "send_notification", side_effect=accepted) as send,
        ):
            self.worker.tick(now=60)
            replacement = bot.Worker(self.db, self.root, 50000, 1024 * 1024)
            replacement.tick(now=61)
        self.assertEqual(send.call_count, 2)
        self.assertEqual({job["state"] for job in bot.status(self.db, "alice")}, {"sent"})
        self.assertIsNone(wms_sessions.request_owner.get())

    def test_unexpected_failure_before_dispatch_cannot_mark_prepared_report_sent(self):
        self.enqueue()
        stored = threading.Event()
        original_save = self.worker._save_report
        original_current = self.worker._batch_current

        def save(*args):
            filename = original_save(*args)
            stored.set()
            return filename

        def current(*args):
            if stored.is_set():
                raise RuntimeError("unexpected local failure")
            return original_current(*args)

        with (
            patch.object(bot, "read_sheets", side_effect=self.snapshot),
            patch.object(
                bot.onhand_report,
                "fetch",
                side_effect=lambda directory, site, *args, **kwargs: self.inventory(
                    site, *args, **kwargs
                ),
            ),
            patch.object(self.worker, "_save_report", side_effect=save),
            patch.object(self.worker, "_batch_current", side_effect=current),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            with self.assertRaises(RuntimeError):
                self.worker.tick(now=60)
        self.assertTrue(stored.is_set())
        send.assert_not_called()
        self.assertEqual({job["state"] for job in bot.status(self.db, "alice")}, {"error"})
        self.assertIsNone(wms_sessions.request_owner.get())
