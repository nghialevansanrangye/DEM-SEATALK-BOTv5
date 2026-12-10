"""RI command acceptance: requested export interval and row selection stay independent."""

from contextlib import nullcontext
from datetime import datetime, timezone, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from dem_bot import ri_report
from dem_bot.commands import CommandError, default_registry
from dem_bot.ri_filter import RiFilterError, filter_rows
from dem_bot.services import BotServices


class RiCommandContractTests(unittest.TestCase):
    def test_periods_sites_and_case(self):
        for site in ("VNDL", "VNDB", "ALL"):
            for period, days in (("7 day", 7), ("30 day", 30), ("90 day", 90), ("3 tháng", 90)):
                with self.subTest(site=site, period=period):
                    request = default_registry().parse(f"SHEET {site} {period} Return=SPX")
                    self.assertEqual(request.site, None if site == "ALL" else site)
                    self.assertEqual(request.export_days, days)
                    self.assertIsNone(request.done_date)
                    self.assertEqual(request.filters, {"3pl": "SPX"})

    def test_date_and_filter_names_are_independent(self):
        request = default_registry().parse(
            "sheet VNDL 05/12/2026 Box=RIB00122,RIB00124 Received=04/12/2026 "
            'Done=05/12/2026 Location=RS,trống Return="SPX Express" SKU=00123 Qty=4'
        )
        self.assertEqual(request.done_date, "05/12/2026")
        self.assertEqual(
            request.filters,
            {
                "box": "RIB00122,RIB00124",
                "received": "04/12/2026",
                "done": "05/12/2026",
                "loc": "RS,TRONG",
                "3pl": "SPX",
                "sku": "00123",
                "qty": "4",
            },
        )

    def test_invalid_commands_never_reach_export(self):
        for text in (
            "sheet VNDL 31/11/2026",
            "sheet VNDL 05/12/26",
            "sheet OTHER 7 day",
            "sheet VNDL 8 day",
            "sheet VNDL",
            "sheet 7 day",
            "sheet VNDL 7 day Return=SPX 3pl=GHN",
            "sheet VNDL 7 day Qty=4 Received Qty=2",
            "sheet VNDL 7 day Done=31/11/2026",
            "sheet VNDL 7 day Received=5/12/2026",
        ):
            with self.subTest(text=text), self.assertRaises(CommandError):
                default_registry().parse(text)

    def test_default_and_explicit_filters_select_different_rows(self):
        for site in ("VNDL", "VNDB"):
            headers = [
                "SKU Quality",
                "Box ID",
                "Location",
                "Done Time",
                "Return 3PL",
                "Received Qty",
            ]
            rows = [
                ["Damage", "RIB00122", "", "-", "SPX Express", "4"],
                ["Damage", "RIB00124", f"{site}-RS-01-01-1-01", "", "SPX Express", "4"],
                [
                    "Damage",
                    "RIB00122",
                    f"{site}-DBC-01-01-12-01",
                    "12/5/2026 23:59",
                    "SPX Express",
                    "4",
                ],
                ["Damage", "", f"{site}-DBC-01-01-12-01", "12/5/2026 01:00", "SPX Express", "4"],
                ["Damage", "RIB00124", "", "12/4/2026", "SPX Express", "4"],
                ["Good", "RIB00122", "", "12/5/2026", "SPX Express", "4"],
                ["Damage", "RIB00124", "", "12/5/2026", "Giao Hàng Nhanh", "4"],
                ["Damage", "RIB00124", "", "12/5/2026", "SPX Express", "2"],
            ]
            self.assertEqual(
                filter_rows([headers, *rows], site).rows, [rows[i] for i in (0, 1, 4, 6, 7)]
            )
            request = default_registry().parse(
                f"sheet {site} 05/12/2026 Done=05/12/2026 Return=SPX Qty=4"
            )
            self.assertEqual(
                filter_rows([headers, *rows], site, filters=request.filters).rows, rows[2:4]
            )
            request = default_registry().parse(
                f"sheet {site} 7 day Box=RIB00122,RIB00124 Done=05/12/2026 Return=SPX Qty=4"
            )
            self.assertEqual(
                filter_rows([headers, *rows], site, filters=request.filters).rows, [rows[2]]
            )

    def test_done_blanks_skip_but_corrupt_nonempty_dates_fail(self):
        headers = ["Sku Quality", "Done Time"]
        rows = [["Damage", value] for value in ("-", None, "", "12/5/2026 15:00")]
        self.assertEqual(
            filter_rows([headers, *rows], "VNDL", filters={"done": "05/12/2026"}).rows, rows[-1:]
        )
        with self.assertRaises(RiFilterError):
            filter_rows([headers, ["Damage", "not-a-date"]], "VNDL", filters={"done": "05/12/2026"})

    def test_command_service_export_and_writer_contract(self):
        cases = [
            (
                "sheet VNDL 05/12/2026 Done=04/12/2026",
                {"export_date": "05/12/2026"},
                {"filters": {"done": "04/12/2026"}},
                ["VNDL"],
            ),
            (
                "sheet VNDB 7 day Done=05/12/2026",
                {"export_days": 7},
                {"filters": {"done": "05/12/2026"}},
                ["VNDB"],
            ),
            (
                "sheet ALL 30 day Received=05/12/2026",
                {},
                {"filters": {"received": "05/12/2026"}},
                ["VNDL", "VNDB"],
            ),
            ("sheet VNDL 05/12/2026", {"export_date": "05/12/2026"}, {}, ["VNDL"]),
            (
                "cập nhật sheet VNDL 05/12/2026 Return=SPX",
                {"export_date": "05/12/2026"},
                {"filters": {"3pl": "SPX"}},
                ["VNDL"],
            ),
            (
                "cập nhật sheet VNDL done=05/12/2026",
                {},
                {"filters": {"done": "05/12/2026"}},
                ["VNDL"],
            ),
        ]
        for text, export_args, writer_args, sites in cases:
            with (
                self.subTest(text=text),
                tempfile.TemporaryDirectory() as folder,
                patch.object(
                    ri_report.wms_sessions,
                    "warehouse_scope",
                    side_effect=lambda site: nullcontext(),
                ) as scope,
                patch.object(ri_report.wms_sessions, "desktop_opener", return_value=Mock()),
                patch.object(ri_report.seatalk, "load_config", return_value={"enabled": True}),
                patch.object(
                    ri_report, "export_one", return_value=("test.xlsx", b"offline report")
                ) as exporting,
                patch.object(
                    ri_report.ri_sheet,
                    "append_report",
                    return_value={"count": 0, "wms_qty": "0", "sku_count": 0},
                ) as writing,
            ):
                service = BotServices(Path(folder) / "bot.db", folder, "test", 100, 1000)
                result = service.execute(text)
                self.assertTrue(result["ok"], result)
                self.assertEqual([call.args[0] for call in scope.call_args_list], sites)
                self.assertEqual([call.args[1] for call in exporting.call_args_list], sites)
                self.assertEqual(writing.call_count, len(sites))
                for call in exporting.call_args_list:
                    actual = {
                        key: value for key, value in call.kwargs.items() if key != "pending_path"
                    }
                    self.assertEqual(actual, export_args)
                for call in writing.call_args_list:
                    self.assertEqual(call.kwargs, writer_args)
                self.assertEqual(list(Path(folder).rglob("*.xlsx")), [])

    def test_single_date_is_full_vietnam_calendar_day(self):
        with (
            patch.object(ri_report, "_tasks", return_value={}),
            patch.object(
                ri_report, "_call", side_effect=ri_report.ReportError("offline stop")
            ) as call,
        ):
            with self.assertRaises(ri_report.ReportError):
                ri_report.export_one(None, "VNDL", export_date="05/12/2026")
            params = call.call_args.kwargs
            tz = timezone(timedelta(hours=7))
            self.assertEqual(
                datetime.fromtimestamp(params["start"], tz).isoformat(), "2026-12-05T00:00:00+07:00"
            )
            self.assertEqual(
                datetime.fromtimestamp(params["end"], tz).isoformat(), "2026-12-05T23:59:59+07:00"
            )
            self.assertEqual(params["date_reference"], 2)

    def test_other_command_routing_is_unchanged(self):
        for text, command in (
            ("check gap", "inventory.reconcile_all"),
            ("đối chiếu VNDL", "inventory.reconcile"),
            ("rack VNDB RIB00122", "ri.rack"),
            ("qc danh sách", "ri.qc.status"),
            ("gửi mail", "email.prepare"),
            ("xác nhận gửi mail", "email.confirm"),
            ("đối soát SPX 05/12/2026", "handover.compare"),
        ):
            self.assertEqual(default_registry().parse(text).command_id, command)
