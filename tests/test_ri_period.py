import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from dem_bot.commands import default_registry
from dem_bot import report_protocol, ri_report
from dem_bot.direct_wms import DirectWms


class PeriodTests(unittest.TestCase):
    def test_single_date_matches_supplied_payload(self):
        connection = DirectWms("date-test", lambda: {})
        self.addCleanup(connection.close)
        connection._ready = True
        connection.site = "VNDL"
        with patch.object(connection, "_request", return_value=b"{}") as request:
            connection.ri_report("create", start=1795366800, end=1795453199, date_reference=2)
            extra = json.loads(request.call_args.kwargs["body"]["extra_data"])
            self.assertEqual(
                (extra["timeRange"], extra["date_reference"], extra["time_from"], extra["time_to"]),
                (0, 2, 1795366800, 1795453199),
            )

    def test_date_export_persists_and_cannot_resume_another_day(self):
        with tempfile.TemporaryDirectory() as folder:
            pending = Path(folder) / "pending.json"
            with (
                patch.object(ri_report, "_tasks", return_value={}),
                patch.object(ri_report, "_call", side_effect=ri_report.ReportError("stop")) as call,
            ):
                with self.assertRaises(ri_report.ReportError):
                    ri_report.export_one(
                        None,
                        "VNDL",
                        export_date="23/11/2026",
                        clock=lambda: 1795400754,
                        pending_path=pending,
                    )
                self.assertEqual(
                    call.call_args.kwargs, dict(start=1795366800, end=1795453199, date_reference=2)
                )
                self.assertEqual(json.loads(pending.read_text())["export_date"], "23/11/2026")
            with patch.object(ri_report, "_call") as call:
                for other in ("22/11/2026", None):
                    with self.assertRaises(ri_report.ReportError):
                        ri_report.export_one(
                            None,
                            "VNDL",
                            export_date=other,
                            clock=lambda: 1795400754,
                            pending_path=pending,
                        )
                call.assert_not_called()

    def test_single_date_rejects_partial_day_or_wrong_reference(self):
        for end, ref in [(1795453198, 2), (1795453199, 1), (1795453199, True)]:
            with self.subTest(end=end, ref=ref), self.assertRaises(ValueError):
                report_protocol.validate_request(
                    dict(
                        operation="create",
                        site="VNDL",
                        identity="a" * 64,
                        start=1795366800,
                        end=end,
                        date_reference=ref,
                    )
                )

    def test_commands_with_both_sites_and_filters(self):
        for site in ("VNDB", "VNDL", ""):
            for period, days in [("7 ngày", 7), ("30 ngày", 30), ("3 tháng", 90), ("90 ngày", 90)]:
                request = default_registry().parse(
                    f"cập nhật sheet {site} {period} box=RIB00302 loc=RS,trống"
                )
                self.assertEqual(request.export_days, days)
                self.assertEqual(request.site, site or None)
                self.assertEqual(request.filters["box"], "RIB00302")
        self.assertEqual(default_registry().parse("cập nhật sheet").export_days, 30)

    def test_exact_wms_payload_ranges(self):
        connection = DirectWms("period-test", lambda: {})
        self.addCleanup(connection.close)
        connection._ready = True
        connection.site = "VNDB"
        end = 1795400754
        for days, value in [(7, 2), (30, 3), (90, 4)]:
            with patch.object(connection, "_request", return_value=b"{}") as request:
                connection.ri_report("create", start=end - days * 86400, end=end)
                extra = json.loads(request.call_args.kwargs["body"]["extra_data"])
                self.assertEqual(extra["timeRange"], value)
                self.assertEqual(extra["time_to"] - extra["time_from"], days * 86400)

    def test_export_passes_period_and_persists_before_post(self):
        for days in (7, 30, 90):
            with tempfile.TemporaryDirectory() as folder:
                pending = Path(folder) / "pending.json"
                with (
                    patch.object(ri_report, "_tasks", return_value={}),
                    patch.object(
                        ri_report, "_call", side_effect=ri_report.ReportError("stop")
                    ) as call,
                ):
                    with self.assertRaises(ri_report.ReportError):
                        ri_report.export_one(
                            None,
                            "VNDB",
                            export_days=days,
                            clock=lambda: 1795400754,
                            pending_path=pending,
                        )
                    self.assertEqual(
                        call.call_args.kwargs["end"] - call.call_args.kwargs["start"], days * 86400
                    )
                    self.assertEqual(json.loads(pending.read_text())["export_days"], days)
                with patch.object(ri_report, "_call") as call:
                    with self.assertRaises(ri_report.ReportError):
                        ri_report.export_one(
                            None,
                            "VNDB",
                            export_days=7 if days != 7 else 90,
                            clock=lambda: 1795400754,
                            pending_path=pending,
                        )
                    call.assert_not_called()

    def test_report_center_list_remains_bounded(self):
        with self.assertRaises(ValueError):
            report_protocol.validate_request(
                dict(
                    operation="list",
                    site="VNDB",
                    identity="a" * 64,
                    start=1795400754 - 90 * 86400,
                    end=1795400754,
                    page=1,
                )
            )
