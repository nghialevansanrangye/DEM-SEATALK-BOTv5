import csv
import io
import json
import datetime as dt
from pathlib import Path
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot import reconcile_bot as bot
from dem_bot import wms_sessions
from dem_bot.sheet_source import SheetSnapshot, SheetTab

calendar_month = bot.current_month

LOC = "VNDL-DBC-02-01-4-01"
SHEET = [["SKU ID", "Location_id", "On-hand Qty"], ["001", LOC, "2"]]


def sheet_snapshot(rows=SHEET, title="VNDL - Dame BF"):
    return SheetSnapshot((SheetTab(title, rows),))


class WmsFailureDiagnosticsTests(unittest.TestCase):
    def test_location_and_total_reports_share_month_site_and_zone_scope(self):
        loc = "VNDL-DBC-01-01-12-01"
        expected = {
            (12, "001", loc): 2,
            (12, "002", "VNDL-IMBC-01-01-12-01"): 3,
            (11, "003", "VNDL-DBC-01-01-11-01"): 4,
            (12, "004", "VNDB-DBC-01-01-12-01"): 5,
        }
        rows = [{"sku": "001", "location": loc, "quantity": 2}]
        details = bot.compare(expected, {"DBC"}, rows, "VNDL", 12)
        totals = bot.compare_skus(expected, {"DBC"}, rows, "VNDL", 12)
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0][-1], "match")
        text, csv_data = bot.report(
            "VNDL", totals, {"DBC"}, 12, sku_totals=True, location_results=details
        )
        self.assertIn("Lệch theo location: 0 SKU", text)
        self.assertEqual(len(list(csv.reader(io.StringIO(csv_data)))), 1)

    def test_probe_and_native_http_failures_keep_only_status_code_and_relevant_advice(self):
        errors = (
            ValueError("WMS từ chối HTTP 403. Đăng nhập hoặc chọn lại kho trong app."),
            HTTPError("https://private.invalid/?secret=TOKEN", 403, "SECRET", {}, None),
        )
        for error in errors:
            with self.subTest(error=type(error).__name__):
                text = bot.failure_detail("Phiên WMS", error)
                self.assertIn("HTTP 403", text)
                self.assertIn("có quyền kho bị lỗi", text)
                self.assertNotIn("private.invalid", text)
                self.assertNotIn("SECRET", text)
                self.assertNotIn("TOKEN", text)
        text = bot.failure_detail("Đọc Google Sheets", errors[1])
        self.assertIn("HTTP 403", text)
        self.assertNotIn("có quyền kho bị lỗi", text)

    def test_fixed_retcode_and_registry_errors_remain_safe(self):
        text = bot.failure_detail(
            "Phiên WMS", ValueError("WMS chưa xác nhận phiên đăng nhập. retcode=-10001")
        )
        self.assertIn("retcode=-10001", text)
        for site in ("VNDB", "VNDL"):
            text = bot.failure_detail(
                "Phiên WMS",
                ValueError(
                    "Chưa kết nối WMS cho "
                    + site
                    + ". Đăng nhập WMS và kết nối kho đang chọn trong app."
                ),
            )
            self.assertIn("chờ app báo đã tự kết nối", text)

    def test_arbitrary_error_text_and_suffixes_are_never_exposed(self):
        for error in (
            ValueError("WMS chưa xác nhận phiên đăng nhập. retcode=-10001 SECRET"),
            ValueError("WMS từ chối HTTP 403. Đăng nhập hoặc chọn lại kho trong app. SECRET"),
            ValueError("SECRET_COOKIE"),
            RuntimeError("Tài khoản WMS đã đổi; kết nối lại trước khi tra cứu. SECRET"),
        ):
            with self.subTest(error=type(error).__name__):
                text = bot.failure_detail("Phiên WMS", error)
                self.assertNotIn("SECRET", text)
                self.assertNotIn("retcode", text)
                self.assertNotIn("HTTP 403", text)


class BotTests(unittest.TestCase):
    def test_zone_failure_preserves_safe_reason_without_remote_secrets(self):
        reason = "Tổng bản ghi WMS không hợp lệ hoặc vượt DEM_MAX_ROWS."
        detail = bot.failure_detail("Tải đầy đủ zone WMS", ValueError("VNDB / zone DBC: " + reason))
        self.assertIn("VNDB / zone DBC", detail)
        self.assertIn(reason, detail)
        detail = bot.failure_detail(
            "Tải đầy đủ zone WMS", ValueError("VNDB / zone DBC: secret-token")
        )
        self.assertNotIn("secret-token", detail)

    def setUp(self):
        self.month_patch = patch.object(bot, "current_month", return_value=4)
        self.month_patch.start()
        self.addCleanup(self.month_patch.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.db = self.directory / "bot.sqlite3"
        self.config = {"enabled": True, "private_sheet": True, "daily_sites": ["VNDB"]}
        (self.directory / "bot.json").write_text(json.dumps(self.config))
        self.worker = bot.Worker(self.db, self.directory, 50000, 1024 * 1024)

    def enqueue(self, owner="alice", site="VNDL", now=0, delay=0):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            bot.enqueue(cx, owner, site, now, delay=delay)

    def report_csv(self, owner="alice"):
        name = bot.status(self.db, owner)[0].get("report_file")
        return (self.directory / "reports" / name).read_text(encoding="utf-8-sig") if name else None

    def test_unstable_sheet_is_not_published_against_export(self):
        self.enqueue()
        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(
                bot, "read_sheets", side_effect=[sheet_snapshot(), sheet_snapshot([SHEET[0]])]
            ),
            patch.object(bot.onhand_report, "fetch", return_value=[]) as exported,
            patch.object(bot.seatalk, "send_notification", return_value=True),
        ):
            self.worker.tick(now=60)
        self.assertIsNone(self.report_csv())
        self.assertEqual(exported.call_count, 1)
        audit = json.loads((self.directory / "gap-snapshots.jsonl").read_text())
        self.assertFalse(audit["stable"])
        self.assertNotEqual(audit["first"]["sheet"], audit["second"]["sheet"])
        self.assertEqual(audit["first"]["wms"], audit["second"]["wms"])

    def test_fixed_five_zones_even_when_file_has_no_inventory(self):
        self.enqueue()

        def search(directory, site, month, zones, *args, **kwargs):
            self.assertEqual(set(zones), bot.GAP_ZONES)
            self.assertEqual(month, 4)
            return [
                {"sku": zone, "location": f"VNDL-{zone}-01-01-4-01", "quantity": 3}
                for zone in zones
            ]

        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(bot, "read_sheets", return_value=sheet_snapshot([SHEET[0]])),
            patch.object(bot.onhand_report, "fetch", side_effect=search) as query,
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
        self.assertEqual(query.call_count, 1)
        self.assertIn("File thiếu: 5 SKU", send.call_args.args[2])
        rows = list(csv.reader(io.StringIO(self.report_csv())))
        self.assertEqual({row[0] for row in rows[1:]}, bot.GAP_ZONES)
        self.assertTrue(all(float(row[3]) == 3 for row in rows[1:]))

    def test_sku_totals_across_locations_and_both_missing_directions(self):
        expected = {
            (4, "SAME", LOC): 2,
            (4, "SAME", LOC.replace("DBC", "DRT")): 3,
            (4, "FILE_ONLY", LOC): 7,
            (4, "DIFF", LOC): 8,
            (3, "OLD_FILE", LOC.replace("-4-", "-3-")): 99,
            (4, "OUTSIDE", LOC.replace("DBC", "ABC")): 99,
        }
        rows = [
            {"sku": sku, "location": loc, "quantity": qty}
            for sku, loc, qty in [
                ("SAME", LOC.replace("DBC", "DWH"), 5),
                ("WMS_ONLY", LOC.replace("DBC", "EBD"), 6),
                ("DIFF", LOC.replace("DBC", "DMT"), 2),
                ("OLD_WMS", LOC.replace("-4-", "-3-"), 99),
                ("OUTSIDE_WMS", LOC.replace("DBC", "ABC"), 99),
            ]
        ]
        result = bot.compare_skus(expected, bot.GAP_ZONES, rows, "VNDL", 4)
        values = {row[1]: row[3:] for row in result}
        self.assertEqual(
            values,
            {
                "SAME": (5, 5, 0, "match"),
                "FILE_ONLY": (7, None, -7, "missing"),
                "WMS_ONLY": (None, 6, 6, "wms-only"),
                "DIFF": (8, 2, -6, "quantity"),
            },
        )

    def test_unstable_sheet_is_not_published_as_a_gap_count(self):
        self.enqueue()
        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(
                bot,
                "read_sheets",
                side_effect=[
                    sheet_snapshot(),
                    sheet_snapshot([SHEET[0], ["001", LOC, "3"]]),
                ],
            ),
            patch.object(
                bot.onhand_report,
                "fetch",
                return_value=[
                    {"sku": "001", "location": LOC, "quantity": 2},
                ],
            ),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
        self.assertIsNone(self.report_csv())
        self.assertIn("chưa ổn định", send.call_args.args[2])

    def test_snapshot_signature_ignores_row_order(self):
        expected, _, zones = bot.parse(SHEET, "VNDL")
        rows = [{"sku": sku, "location": LOC, "quantity": 2} for sku in ("001", "002")]
        self.assertEqual(
            bot.snapshot_signature(expected, zones, rows, "VNDL", 4),
            bot.snapshot_signature(expected, zones, rows[::-1], "VNDL", 4),
        )

    def vndb_sources(self):
        loc = LOC.replace("VNDL", "VNDB")
        return SheetSnapshot(
            (
                SheetTab("VNDB - Dame BF", [["Sku", "Location_id", "WMS Qty"], ["001", loc, "2"]]),
                SheetTab(
                    "SURPLUS - VNDB Damage After",
                    [["Location_id", "Actual Qty", "Sku", "WMS Qty"], [loc, "99", "001", "3"]],
                ),
                SheetTab("SURPLUS - VNDB Missing After", [["Sku", "Location_id", "WMS Qty"]]),
            ),
            skipped=("VNDB - Cell list.26",),
        )

    def test_aggregate_all_vndb_sources_handles_header_order_and_empty_tab(self):
        snapshot = self.vndb_sources()
        groups, zones, sources = bot.parse_sheets(snapshot, "VNDB")
        loc = LOC.replace("VNDL", "VNDB")
        self.assertEqual(groups, {(4, "001", loc): 5})
        self.assertEqual(zones, {"DBC"})
        self.assertEqual(len(sources), 3)
        result = bot.compare(
            groups, zones, [{"sku": "001", "location": loc, "quantity": 5}], "VNDB", month=4
        )
        self.assertEqual(result[0][-1], "match")
        text, _ = bot.report("VNDB", result, zones, 4, sources, snapshot.skipped)
        self.assertIn("Khớp: 1 dòng", text)
        self.assertNotIn("SKU | Location | Qty file | Qty WMS", text)
        self.assertNotIn("Sheet ", text)
        for title in (*sources, *snapshot.skipped):
            self.assertNotIn(title, text)

    def test_vndb_worker_reports_one_merged_check_and_unlisted_wms_stock(self):
        snapshot = self.vndb_sources()
        self.enqueue(site="VNDB")
        loc = LOC.replace("VNDL", "VNDB")
        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(bot, "read_sheets", return_value=snapshot) as read,
            patch.object(
                bot.onhand_report,
                "fetch",
                return_value=[
                    {"sku": "001", "location": loc, "quantity": 5},
                    {"sku": "009", "location": loc, "quantity": 2},
                ],
            ) as search,
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
        self.assertEqual(read.call_args.args[3], "VNDB")
        self.assertEqual(search.call_count, 1)
        self.assertEqual(search.call_args.args[3], bot.GAP_ZONES)
        self.assertEqual(send.call_count, 1)
        self.assertIn("Khớp: 1 SKU", send.call_args.args[2])
        self.assertIn("File thiếu: 1 SKU", send.call_args.args[2])
        self.assertIn("009", self.report_csv())
        self.assertEqual(bot.status(self.db, "alice")[0]["state"], "sent")

    def test_bad_second_source_aborts_before_wms_and_names_failing_tab(self):
        good = self.vndb_sources().tabs[0]
        snapshot = SheetSnapshot(
            (
                good,
                SheetTab(
                    "SURPLUS - VNDB Damage After",
                    [["Sku", "Location_id"], ["001", LOC.replace("VNDL", "VNDB")]],
                ),
            )
        )
        self.enqueue(site="VNDB")
        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(bot, "read_sheets", return_value=snapshot),
            patch.object(bot.onhand_report, "fetch") as search,
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
        search.assert_not_called()
        self.assertIsNone(self.report_csv())
        self.assertIn("SURPLUS - VNDB Damage After", send.call_args.args[2])
        self.assertEqual(bot.status(self.db, "alice")[0]["state"], "error")

    def test_multi_tab_row_budget_counts_duplicates_before_grouping(self):
        row = ["001", LOC.replace("VNDL", "VNDB"), "1"]
        headers = ["Sku", "Location_id", "WMS Qty"]
        snapshot = SheetSnapshot(
            (SheetTab("VNDB A", [headers, row, row]), SheetTab("VNDB B", [headers, row]))
        )
        with self.assertRaises(bot.SheetSourceError) as caught:
            bot.parse_sheets(snapshot, "VNDB", max_rows=2)
        self.assertEqual(caught.exception.title, "VNDB B")
        self.assertIn("giới hạn", caught.exception.reason)

    def test_empty_sources_and_duplicate_metadata_do_not_make_false_match(self):
        with self.assertRaises(bot.SheetSourceError):
            bot.parse_sheets(SheetSnapshot((SheetTab("VNDB Empty", []),)), "VNDB")
        tab = self.vndb_sources().tabs[0]
        with self.assertRaises(bot.SheetSourceError):
            bot.parse_sheets(SheetSnapshot((tab, tab)), "VNDB")

    def test_existing_inventory_template_finds_sku_location_and_wms_qty(self):
        headers = [""] * 47
        headers[0], headers[7], headers[9], headers[10] = "Day", "Sku", "WMS Qty", "Actual Qty"
        headers[23], headers[24] = "MAP LOCA", "Location_id"
        # An alternative quantity column must not override WMS Qty.
        headers[5] = "On-hand Qty"
        row = [""] * 47
        row[0], row[7], row[9], row[10] = "05/11/2026", "16553112165_162069184231", "2", "99"
        row[5], row[23], row[24] = "88", "VNDL-NRP-01-01-11-01", "VNDL-DWH-01-01-11-01"
        formula_row = [""] * 47
        formula_row[6], formula_row[17], formula_row[15] = "#REF!", "#N/A", "Critical"
        dropdown_row = [""] * 47
        dropdown_row[15] = "Critical"
        groups, months, zones = bot.parse([headers, formula_row, row, dropdown_row, []], "VNDL")
        self.assertEqual(groups, {(11, "16553112165_162069184231", row[24]): 2})
        self.assertEqual((months, zones), ({11}, {"DWH"}))
        result = bot.compare(
            groups,
            zones,
            [
                {"sku": row[7], "location": row[23], "quantity": 99},
                {"sku": row[7], "location": row[24], "quantity": 2},
            ],
            "VNDL",
            month=11,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][-1], "match")
        invalid = row.copy()
        invalid[9] = "#REF!"
        with self.assertRaises(ValueError):
            bot.parse([headers, invalid], "VNDL")

    def test_grouping_scope_missing_extra_and_validation(self):
        expected, months, zones = bot.parse(
            SHEET
            + [
                ["001", LOC, "3"],
                ["002", LOC, "1"],
                ["003", LOC, "9"],
                ["9", LOC.replace("VNDL", "VNDB"), "10"],
            ],
            "VNDL",
        )
        result = bot.compare(
            expected,
            zones,
            [
                {"sku": "001", "location": LOC, "quantity": 5},
                {"sku": "002", "location": LOC, "quantity": 3},
                {"sku": "004", "location": LOC, "quantity": 1},
                {"sku": "001", "location": "VNDL-DBC-02-01-5-01", "quantity": 90},
            ],
            "VNDL",
        )
        self.assertEqual([r[-1] for r in result], ["match", "quantity", "missing", "wms-only"])
        self.assertEqual(result[1][-2], 2)
        with self.assertRaises(ValueError):
            bot.parse(SHEET + [["X", LOC, "-1"]], "VNDL")
        with self.assertRaises(ValueError):
            bot.parse(SHEET, "VNDB")
        with self.assertRaises(ValueError):
            bot.compare(
                expected,
                zones,
                [{"sku": "X", "location": LOC.replace("VNDL", "VNDB"), "quantity": 1}],
                "VNDL",
            )

    def test_debounce_persistence_and_no_early_send(self):
        self.enqueue(now=0, delay=60)
        self.enqueue(now=100, delay=60)
        with (
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
            patch.object(bot, "read_sheets") as read,
        ):
            self.worker.tick(now=159)
            send.assert_not_called()
            read.assert_not_called()
        job = bot.status(self.db, "alice")[0]
        self.assertEqual((job["due"], job["state"]), (160, "pending"))
        self.assertEqual(bot.status(self.db, "bob"), [])
        bot.Worker(self.db, self.directory, 50000, 1024)
        self.assertEqual(bot.status(self.db, "alice")[0]["due"], 160)

    def test_worker_uses_originating_owner_fresh_wms_and_sends_once(self):
        self.enqueue()

        def credentials(site):
            self.assertEqual(wms_sessions.request_owner.get(), "alice")
            self.assertEqual(site, "VNDL")

        with (
            patch.object(wms_sessions, "credentials", side_effect=credentials),
            patch.object(bot, "read_sheets", return_value=sheet_snapshot()),
            patch.object(
                bot.onhand_report,
                "fetch",
                return_value=[{"sku": "001", "location": LOC, "quantity": 3}],
            ) as search,
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
            self.worker.tick(now=61)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(search.call_args.args[1:3], ("VNDL", 4))
            self.assertIn("Lệch Qty: 1 SKU", send.call_args.args[2])
            self.assertIn("001", self.report_csv())
        self.assertIsNone(wms_sessions.request_owner.get())
        self.assertEqual(bot.status(self.db, "alice")[0]["state"], "sent")

    def test_complete_zone_read_finds_absent_sku_location_and_other_month(self):
        expected, _, zones = bot.parse(SHEET, "VNDL")
        extra_loc = LOC.replace("4-01", "4-02")
        other_month = LOC.replace("4-01", "11-01")
        batch = [
            {"sku": "001", "location": LOC, "quantity": 2},
            {"sku": "001", "location": extra_loc, "quantity": 3},
            {"sku": "002", "location": extra_loc, "quantity": 5},
            {"sku": "003", "location": other_month, "quantity": 7},
        ]
        with patch.object(
            bot.wms_search,
            "search",
            return_value={"site": "VNDL", "rows": batch, "scanned_records": 4},
        ) as query:
            rows = bot.fetch_scope_inventory("VNDL", zones, 100, 10000)
        self.assertEqual(query.call_args.args[1], ["DBC"])
        self.assertNotIn("sku_upc_code", query.call_args.kwargs)
        result = bot.compare(expected, zones, rows, "VNDL")
        self.assertEqual([r[-1] for r in result], ["match", "wms-only", "wms-only"])
        text, attachment = bot.report("VNDL", result, zones)
        self.assertIn("File thiếu: 2 dòng", text)
        self.assertNotIn("Tháng hiện tại", text)
        self.assertNotIn("003", attachment)
        self.assertNotIn(other_month, attachment)

    def test_worker_reports_wholly_absent_sku_instead_of_all_matched(self):
        self.enqueue()
        extra = {"sku": "999", "location": LOC.replace("4-01", "4-02"), "quantity": 4}
        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(bot, "read_sheets", return_value=sheet_snapshot()),
            patch.object(
                bot.onhand_report,
                "fetch",
                return_value=[{"sku": "001", "location": LOC, "quantity": 2}, extra],
            ),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
        self.assertIn("File thiếu: 1 SKU", send.call_args.args[2])
        self.assertIn("999", self.report_csv())
        self.assertIn(extra["location"], self.report_csv())

    def test_vietnam_month_rollover_and_missing_entire_month_in_sheet(self):
        self.assertEqual(
            calendar_month(dt.datetime(2026, 10, 31, 16, 59, tzinfo=dt.timezone.utc)), 10
        )
        self.assertEqual(
            calendar_month(dt.datetime(2026, 10, 31, 17, 0, tzinfo=dt.timezone.utc)), 11
        )
        self.assertEqual(
            calendar_month(dt.datetime(2026, 12, 31, 17, 0, tzinfo=dt.timezone.utc)), 1
        )
        expected, _, zones = bot.parse(SHEET, "VNDL")
        rows = [
            {"sku": "NEW", "location": LOC.replace("4-01", "11-01"), "quantity": 3},
            {"sku": "001", "location": LOC, "quantity": 2},
        ]
        with patch.object(bot, "current_month", return_value=11):
            result = bot.compare(expected, zones, rows, "VNDL")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][1], "NEW")
        self.assertEqual(result[0][-1], "wms-only")

    def test_zone_failure_never_sends_partial_discrepancy_report(self):
        self.enqueue()
        rows = SHEET + [["002", LOC.replace("DBC", "DWH"), "1"]]
        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(bot, "read_sheets", return_value=sheet_snapshot(rows)),
            patch.object(bot.onhand_report, "fetch", side_effect=ValueError("denied")) as query,
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
        self.assertEqual(query.call_count, 1)
        self.assertIsNone(self.report_csv())
        self.assertIn("Tải Onhand WMS", send.call_args.args[2])
        self.assertEqual(bot.status(self.db, "alice")[0]["state"], "error")

    def test_zone_budget_cancellation_and_scope_are_complete(self):
        with patch.object(
            bot.wms_search,
            "search",
            side_effect=[{"rows": [], "scanned_records": 7}, {"rows": [], "scanned_records": 4}],
        ) as query:
            with self.assertRaisesRegex(ValueError, "giới hạn"):
                bot.fetch_scope_inventory("VNDL", {"DBC", "DWH"}, 10, 10000)
            self.assertEqual(query.call_args_list[1].args[2], 3)
        with (
            patch.object(bot.wms_search, "search", return_value={"rows": []}),
            self.assertRaises(ValueError),
        ):
            checks = iter([False, True])
            bot.fetch_scope_inventory("VNDL", {"DBC"}, 10, 10000, cancelled=lambda: next(checks))
        expected, _, zones = bot.parse(SHEET, "VNDL")
        outside = [{"sku": "999", "location": LOC.replace("DBC", "DWH"), "quantity": 1}]
        self.assertEqual(bot.compare(expected, zones, outside, "VNDL")[0][-1], "missing")
        with self.assertRaisesRegex(ValueError, "sai kho"):
            bot.compare(
                expected,
                zones,
                [{"sku": "999", "location": LOC.replace("VNDL", "VNDB"), "quantity": 1}],
                "VNDL",
            )

    def test_expired_wms_sends_failure_without_false_discrepancies(self):
        self.enqueue()
        with (
            patch.object(wms_sessions, "credentials", side_effect=ValueError("SECRET")),
            patch.object(bot, "read_sheets") as read,
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
            read.assert_not_called()
            self.assertIsNone(self.report_csv())
            self.assertNotIn("SECRET", send.call_args.args[2])
        self.assertEqual(bot.status(self.db, "alice")[0]["state"], "error")

    def test_failure_diagnostics_distinguish_sheet_data_and_zone_without_secrets(self):
        for component, stage in [
            ("sheet", "Đọc Google Sheets"),
            ("parse", "Đọc dữ liệu bảng"),
            ("zone", "Tải Onhand WMS"),
        ]:
            with self.subTest(component=component):
                self.enqueue()
                with (
                    patch.object(wms_sessions, "credentials"),
                    patch.object(
                        bot,
                        "read_sheets",
                        side_effect=ValueError("SECRET_URL") if component == "sheet" else None,
                        return_value=sheet_snapshot(),
                    ),
                    patch.object(
                        bot,
                        "parse_sheets",
                        side_effect=(
                            ValueError("Sheet có SKU trống hoặc số lượng không hợp lệ.")
                            if component == "parse"
                            else None
                        ),
                        return_value=({(4, "001", LOC): 2}, {"DBC"}, ("VNDL - Dame BF",)),
                    ),
                    patch.object(
                        bot.onhand_report,
                        "fetch",
                        side_effect=ValueError("SECRET_COOKIE") if component == "zone" else None,
                        return_value=[],
                    ),
                    patch.object(bot.seatalk, "send_notification", return_value=True) as send,
                ):
                    self.worker.tick(now=60)
                    text = send.call_args.args[2]
                    self.assertIn(stage, text)
                    self.assertNotIn("SECRET", text)
                    self.assertIsNone(self.report_csv())
                    if component == "parse":
                        self.assertIn("SKU trống", text)

    def test_seatalk_is_the_only_notification_channel_and_never_retried(self):
        for outcome in (True, False, bot.seatalk.SeaTalkError("SeaTalk từ chối yêu cầu, mã 101.")):
            with self.subTest(outcome=type(outcome).__name__):
                self.enqueue()
                with (
                    patch.object(wms_sessions, "credentials"),
                    patch.object(bot, "read_sheets", return_value=sheet_snapshot()),
                    patch.object(bot.onhand_report, "fetch", return_value=[]),
                    patch.object(
                        bot.seatalk,
                        "send_notification",
                        side_effect=outcome if isinstance(outcome, Exception) else None,
                        return_value=outcome,
                    ) as send,
                ):
                    self.worker.tick(now=60)
                    self.worker.tick(now=61)
                self.assertEqual(send.call_count, 1)
                self.assertEqual(send.call_args.args[0], self.directory)
                state = bot.status(self.db, "alice")[0]
                self.assertEqual(state["state"], "sent" if outcome is True else "error")
                self.assertNotIn("Email", state["detail"])
                self.assertNotIn("email", state["detail"])
                self.assertIn("WMS thiếu: 1 SKU", send.call_args.args[2])
                self.assertIn("001", self.report_csv())
                if outcome is True:
                    self.assertIn("SeaTalk đã chấp nhận", state["detail"])
                elif isinstance(outcome, Exception):
                    self.assertIn("101", state["detail"])

    def test_new_request_after_report_suppresses_superseded_seatalk_message(self):
        self.enqueue()
        original_report = bot.report

        def report(*args, **kwargs):
            self.enqueue(now=61)
            return original_report(*args, **kwargs)

        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(bot, "read_sheets", return_value=sheet_snapshot()),
            patch.object(bot.onhand_report, "fetch", return_value=[]),
            patch.object(bot, "report", side_effect=report),
            patch.object(bot.seatalk, "send_notification") as send,
        ):
            self.worker.tick(now=60)
        send.assert_not_called()
        self.assertEqual(bot.status(self.db, "alice")[0]["state"], "pending")

    def test_seatalk_uncertainty_is_not_automatically_retried(self):
        self.enqueue()
        with (
            patch.object(wms_sessions, "credentials", side_effect=ValueError()),
            patch.object(
                bot.seatalk, "send_notification", side_effect=TimeoutError("secret")
            ) as send,
        ):
            self.worker.tick(now=60)
            self.worker.tick(now=61)
            self.assertEqual(send.call_count, 1)
        self.assertNotIn("secret", bot.status(self.db, "alice")[0]["detail"])

    def test_new_request_during_fetch_suppresses_superseded_message(self):
        self.enqueue()

        def read(*args, **kwargs):
            self.enqueue(now=61)
            return sheet_snapshot()

        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(bot, "read_sheets", side_effect=read),
            patch.object(bot.onhand_report, "fetch", return_value=[]),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            self.worker.tick(now=60)
            send.assert_not_called()
        job = bot.status(self.db, "alice")[0]
        self.assertEqual((job["state"], job["due"]), ("pending", 61))

    def test_recovery_does_not_resend_running_job(self):
        self.enqueue()
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute("UPDATE reconcile_jobs SET state='running'")
        bot.Worker(self.db, self.directory, 50000, 1024)
        self.assertEqual(bot.status(self.db, "alice")[0]["state"], "error")

    def test_csv_formula_guard_and_match_summary(self):
        text, csv_text = bot.report(
            "VNDL",
            [
                (4, "=BAD", LOC, 2, 3, 1, "quantity"),
                (4, "ok", LOC, 1, 1, 0, "match"),
                (4, "other-ok", LOC, 7, 7, 0, "match"),
                (4, "ONLY-WMS", LOC, None, 0, 0, "wms-only"),
                (4, "ONLY-FILE", LOC, 0, None, 0, "missing"),
            ],
            zones={"DBC"},
            month=4,
            sources=("VNDL source tab",),
            skipped=("VNDL Cell List",),
        )
        rows = list(csv.reader(io.StringIO(csv_text)))
        self.assertEqual(
            rows,
            [
                ["SKU", "Location", "Qty file", "Qty WMS"],
                ["'=BAD", LOC, "2", "3"],
                ["ONLY-WMS", LOC, "", "0"],
                ["ONLY-FILE", LOC, "0", ""],
            ],
        )
        self.assertEqual(
            text.splitlines()[0],
            "Khớp: 2 dòng · File thiếu: 1 dòng · WMS thiếu: 1 dòng · Lệch Qty: 1 dòng",
        )
        self.assertNotIn("SKU | Location | Qty file | Qty WMS", text)
        self.assertIn("=BAD - " + LOC + "\nSheet 2 / WMS 3 - Lệch số lượng", text)
        self.assertIn("ONLY-WMS - " + LOC + "\nSheet 0 / WMS 0 - Chỉ có trên WMS", text)
        self.assertIn("ONLY-FILE - " + LOC + "\nSheet 0 / WMS 0 - Thiếu trên WMS", text)
        blocks = text.split("\n\n")
        self.assertEqual(len(blocks), 4)
        self.assertTrue(all(len(block.splitlines()) == 2 for block in blocks[1:]))
        for note in (
            "Thời điểm",
            "Tháng hiện tại",
            "Phạm vi",
            "Các tab",
            "CSV",
            "VNDL source tab",
            "VNDL Cell List",
        ):
            self.assertNotIn(note, text)

    def test_bad_config_disables_worker(self):
        (self.directory / "bot.json").write_text("{")
        self.assertFalse(bot.settings(self.directory)["enabled"])


if __name__ == "__main__":
    unittest.main()
