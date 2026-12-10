import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from dem_bot import reconcile_bot, ri_report, sheet_source
from tests.test_sheet_source import Session, Response


class OptimizationTests(unittest.TestCase):
    def test_restart_resumes_reading_but_never_uncertain_delivery(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "bot.sqlite3"
            with closing(sqlite3.connect(db)) as cx, cx:
                for site in ("VNDB", "VNDL"):
                    reconcile_bot.enqueue(cx, "owner", site, now=0)
                cx.execute(
                    "UPDATE reconcile_jobs SET state='running',phase='reading' WHERE site='VNDB'"
                )
                cx.execute(
                    "UPDATE reconcile_jobs SET state='running',phase='delivery' WHERE site='VNDL'"
                )
            reconcile_bot.Worker(db, directory, 100, 10000)
            states = {row["site"]: row["state"] for row in reconcile_bot.status(db, "owner")}
            self.assertEqual(states, {"VNDB": "pending", "VNDL": "error"})

    def test_ri_different_warehouse_not_blocked_and_global_reservation_is_atomic(self):
        held = ri_report.acquire_sites("VNDB")
        self.assertIsNotNone(held)
        try:
            self.assertIsNone(ri_report.acquire_sites("VNDB"))
            self.assertIsNone(ri_report.acquire_sites())
            other = ri_report.acquire_sites("VNDL")
            self.assertIsNotNone(other)
            ri_report.release_sites(other)
        finally:
            ri_report.release_sites(held)
        both = ri_report.acquire_sites()
        self.assertIsNotNone(both)
        ri_report.release_sites(both)

    def test_month_reader_fetches_quantities_only_for_current_and_invalid_locations(self):
        session = Session(
            [
                Response({"values": [["Sku", "Location_id", "WMS Qty"]]}),
                Response(
                    {
                        "valueRanges": [
                            {"values": [["OLD", "NEW", "INVALID"]]},
                            {"values": [["VNDL-DBC-01-01-11-01", "VNDL-DBC-01-01-12-01", "bad"]]},
                        ]
                    }
                ),
                Response({"valueRanges": [{}]}),
                Response({"valueRanges": [{"values": [["2", "3"]]}]}),
            ]
        )
        result = sheet_source._inventory_values(
            session,
            "https://example.invalid",
            "'VNDL'",
            sheet_source._Budget(10000),
            "VNDL",
            month=12,
        )
        self.assertEqual(
            result["values"][1:], [["NEW", "VNDL-DBC-01-01-12-01", "2"], ["INVALID", "bad", "3"]]
        )
        self.assertEqual(session.calls[-1][1]["params"]["ranges"], ["'VNDL'!C3:C4"])

    def test_quantity_without_identifiers_is_not_silently_discarded(self):
        session = Session(
            [
                Response({"values": [["Sku", "Location_id", "WMS Qty"]]}),
                Response({"valueRanges": [{}, {}]}),
                Response({"valueRanges": [{"values": [["5"]]}]}),
            ]
        )
        with self.assertRaises(sheet_source.SheetSourceError):
            sheet_source._inventory_values(
                session,
                "https://example.invalid",
                "'VNDL'",
                sheet_source._Budget(10000),
                "VNDL",
                month=12,
            )
