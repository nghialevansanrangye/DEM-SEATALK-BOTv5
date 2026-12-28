import io
import json
import tempfile
import unittest
import zipfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from dem_bot import ri_mail_orders as module
from dem_bot.commands import default_registry, CommandError
from dem_bot.ri_filter import RiFilterError
from dem_bot.services import BotServices


class MailOrdersTests(unittest.TestCase):
    def test_commands(self):
        registry = default_registry()
        for route in ("wh", "spx"):
            request = registry.parse(f"đơn {route} 18/12/2026")
            self.assertEqual(request.command_id, "report.mail_orders")
            self.assertIsNone(request.site)
            self.assertEqual(request.args["route"], route)
            self.assertEqual(request.done_date, "18/12/2026")
        self.assertEqual(registry.parse("đơn wh VNDL 18/12/2026").site, "VNDL")
        reversed_order = registry.parse("đơn wh 18/12/2026 VNDL")
        self.assertEqual(reversed_order.site, "VNDL")
        self.assertEqual(reversed_order.done_date, "18/12/2026")
        combined = registry.parse("đơn 18/12/2026")
        self.assertEqual(combined.command_id, "report.mail_orders")
        self.assertIsNone(combined.args.get("route"))
        self.assertIsNone(combined.site)
        self.assertEqual(combined.done_date, "18/12/2026")
        self.assertEqual(registry.parse("đơn VNDL 18/12/2026").site, "VNDL")
        self.assertEqual(registry.parse("đơn 18/12/2026 VNDL").site, "VNDL")
        self.assertIsNone(registry.parse("đơn").done_date)
        self.assertIsNone(registry.parse("đơn spx").done_date)
        with self.assertRaises(CommandError):
            registry.parse("đơn wh 31/02/2026")

    def select(self, rows, route="wh"):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w"):
            pass
        book = {"rows": rows, "available_sheets": ["RI"], "date_1904": False}
        with patch.object(module, "workbook_members", return_value=None), patch.object(module, "read_xlsx", return_value=book):
            return module.select_orders(stream.getvalue(), route, "18/12/2026")

    def test_filter_exact_arrival_and_deduplicate(self):
        rows = [["LM Tracking Number", "Cancel After Checking", "Arrived Time"],
                ["SPXVN1", "Y", "12/18/2026 12:00"],
                ["SPXVN1", "Y", "12/18/2026 14:00"],
                ["SPXVN2", "N", "12/18/2026"],
                ["SPXVN3", "Y", "12/17/2026"],
                ["SPXVN4", "", "12/18/2026"],
                ["SPXVN5", "Y", "46374.5"]]
        rows = [rows[0] + ["Inbound Type"]] + [row + ["Failed Delivery"] for row in rows[1:]]
        self.assertEqual(self.select(rows), ["SPXVN1", "SPXVN5"])
        rows[0].append("Return 3PL")
        for row in rows[1:]:
            row.append("SPX Express")
        self.assertEqual(self.select(rows, "spx"), ["SPXVN2"])

    def test_spx_requires_carrier_but_wh_does_not(self):
        headers = ["LM Tracking Number", "Cancel After Checking", "Arrived Time", "Return 3PL"]
        rows = [headers,
                ["SPXVN1", "N", "12/18/2026", " SPX   Express "],
                ["SPXVN2", "N", "12/18/2026", "Giao Hàng Nhanh"],
                ["SPXVN3", "N", "12/18/2026", "GHN - Hàng Cồng Kềnh"],
                ["SPXVN4", "N", "12/18/2026", ""],
                ["SPXVN5", "Y", "12/18/2026", "Giao Hàng Nhanh"],
                ["SPXVN6", "Y", "12/18/2026", ""],
                ["SPXVN1", "N", "12/18/2026", "spx express"]]
        rows = [headers + ["Inbound Type"]] + [row + ["Failed Delivery"] for row in rows[1:]]
        self.assertEqual(self.select(rows, "spx"), ["SPXVN1"])
        self.assertEqual(self.select(rows), ["SPXVN5", "SPXVN6"])
        without_carrier = [row[:3] + row[4:] for row in rows]
        self.assertEqual(self.select(without_carrier), ["SPXVN5", "SPXVN6"])
        with self.assertRaisesRegex(RiFilterError, "Return 3PL"):
            self.select(without_carrier, "spx")
        with self.assertRaisesRegex(RiFilterError, "Return 3PL"):
            self.select([rows[0] + ["Return 3PL"], *rows[1:]], "spx")

    def test_missing_columns_fail_before_write(self):
        with self.assertRaises(RiFilterError):
            self.select([["LM Tracking Number"], ["SPXVN1"]])

    def test_failed_delivery_required_for_both_routes(self):
        headers = ["LM Tracking Number", "Cancel After Checking", "Arrived Time", "Return 3PL", "Inbound Type"]
        for route, flag in (("wh", "Y"), ("spx", "N")):
            rows = [headers,
                    ["SPXVN1", flag, "12/18/2026", "SPX Express", " Failed   Delivery "],
                    ["SPXVN2", flag, "12/18/2026", "SPX Express", "Return"],
                    ["SPXVN3", flag, "12/18/2026", "SPX Express", ""]]
            self.assertEqual(self.select(rows, route), ["SPXVN1"])
            with self.assertRaisesRegex(RiFilterError, "Inbound Type"):
                self.select([row[:4] for row in rows], route)
            with self.assertRaisesRegex(RiFilterError, "Inbound Type"):
                self.select([headers + ["Inbound Type"], *rows[1:]], route)

    def test_append_existing_code_and_only_target_column(self):
        for site, column in (("VNDB", "F"), ("VNDL", "J")):
            session = Mock()
            session.put.return_value.status_code = 200
            session.put.return_value.json.return_value = {"updatedCells": 1}
            metadata = {"sheets": [{"properties": {"title": "PGNH_WHs", "gridProperties": {"rowCount": 100}}}]}
            rows = [[site], ["Mã vận chuyển (Good)"]] + [[] for _ in range(13)] + [["SPXVN1"]]
            with patch.object(module.ri_sheet, "_get", side_effect=[metadata, {"values": rows}]):
                self.assertEqual(module.append_orders(session, "test", "wh", site, ["SPXVN1"]), 1)
            body = session.put.call_args.kwargs["json"]
            self.assertEqual(body["range"], f"'PGNH_WHs'!{column}17:{column}17")
            self.assertEqual(body["values"], [["SPXVN1"]])
            self.assertEqual(session.put.call_args.kwargs["params"], {"valueInputOption": "RAW"})

    def test_no_orders_does_not_write(self):
        session = Mock()
        self.assertEqual(module.append_orders(session, "test", "spx", "VNDL", []), 0)
        session.put.assert_not_called()

    def test_write_timeout_is_not_retried(self):
        session = Mock()
        session.put.side_effect = TimeoutError()
        metadata = {"sheets": [{"properties": {"title": "PGNH_SPX", "gridProperties": {"rowCount": 100}}}]}
        with patch.object(module.ri_sheet, "_get", side_effect=[metadata, {"values": [["VNDL"], ["Good"]]}]):
            with self.assertRaises(RiFilterError):
                module.append_orders(session, "test", "spx", "VNDL", ["SPXVN1"])
        self.assertEqual(session.put.call_count, 1)

    def test_run_both_sites_with_dedicated_pending_and_partial_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "email-report.json").write_text(
                json.dumps({"spreadsheet_id": "17mGAO7-SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss"}),
                encoding="utf-8",
            )
            pending_paths = []

            def fake_export(transport, warehouse, pending_path=None, export_date=None):
                pending_paths.append((warehouse, pending_path.name, export_date))
                return ("ri.xlsx", b"bytes")

            with (
                patch.object(module.ri_report, "acquire_sites", return_value=("VNDB", "VNDL")),
                patch.object(module.ri_report, "release_sites") as release_mock,
                patch.object(module.ri_sheet, "open_session", return_value=nullcontext(Mock())),
                patch.object(module.wms_sessions, "warehouse_scope", return_value=nullcontext()),
                patch.object(module.wms_sessions, "desktop_opener", side_effect=[None, Mock()]),
                patch.object(module.ri_report, "export_one", side_effect=fake_export),
                patch.object(module, "select_orders", return_value=["SPXVN1", "SPXVN2"]),
                patch.object(module, "append_orders", return_value=2),
            ):
                result = module.run(data_dir, "wh", "18/12/2026")

            self.assertFalse(result["ok"])
            self.assertEqual(pending_paths, [("VNDL", "pending-mail-orders-VNDL.json", "18/12/2026")])
            self.assertIn("VNDB: Đăng nhập WMS kho VNDB trước.", result["message"])
            self.assertIn("VNDL: Đã nối 2 đơn WH ngày 18/12/2026 vào PGNH_WHs cột J.", result["message"])
            self.assertTrue(result["message"].endswith("Chưa gửi mail."))
            release_mock.assert_called_once_with(("VNDB", "VNDL"))

    def test_services_execute_surfaces_missing_date_and_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            services = BotServices(str(data_dir / "bot.db"), str(data_dir), "owner", 100, 1024 * 1024)
            missing_date = services.execute("đơn spx")
            self.assertFalse(missing_date["ok"])
            self.assertEqual(missing_date["code"], "missing_date")

            missing_config = services.execute("đơn wh 18/12/2026")
            self.assertFalse(missing_config["ok"])
            self.assertEqual(missing_config["code"], "mail_orders_failed")
            self.assertIn("Sheet phiếu gửi mail", missing_config["message"])

    def test_prepare_pending_keeps_same_day_and_clears_other_day_or_corrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            pending = Path(tmp) / "pending-mail-orders-VNDL.json"
            pending.write_text(json.dumps({"export_date": "18/12/2026"}), encoding="utf-8")
            module._prepare_pending(pending, "18/12/2026")
            self.assertTrue(pending.exists())

            module._prepare_pending(pending, "17/12/2026")
            self.assertFalse(pending.exists())

            pending.write_text("{corrupt", encoding="utf-8")
            module._prepare_pending(pending, "17/12/2026")
            self.assertFalse(pending.exists())

    def test_run_clears_pending_immediately_after_export_even_if_select_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "email-report.json").write_text(
                json.dumps({"spreadsheet_id": "17mGAO7-SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss"}),
                encoding="utf-8",
            )
            pending = data_dir / "ri-reports" / "pending-mail-orders-VNDL.json"
            pending.parent.mkdir(parents=True, exist_ok=True)
            pending.write_text(json.dumps({"export_date": "18/12/2026"}), encoding="utf-8")

            def fake_export(transport, warehouse, pending_path=None, export_date=None):
                pending_path.write_text(json.dumps({"export_date": export_date}), encoding="utf-8")
                return ("ri.xlsx", b"bytes")

            with (
                patch.object(module.ri_report, "acquire_sites", return_value=("VNDL",)),
                patch.object(module.ri_report, "release_sites"),
                patch.object(module.ri_sheet, "open_session", return_value=nullcontext(Mock())),
                patch.object(module.wms_sessions, "warehouse_scope", return_value=nullcontext()),
                patch.object(module.wms_sessions, "desktop_opener", return_value=Mock()),
                patch.object(module.ri_report, "export_one", side_effect=fake_export),
                patch.object(module, "select_orders", side_effect=RiFilterError("bad columns")),
            ):
                result = module.run(data_dir, "wh", "17/12/2026", site="VNDL")

            self.assertFalse(result["ok"])
            self.assertIn("bad columns", result["message"])
            self.assertFalse(pending.exists())

    def test_run_combined_splits_wh_and_spx_from_single_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "email-report.json").write_text(
                json.dumps({"spreadsheet_id": "17mGAO7-SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss"}),
                encoding="utf-8",
            )
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w"):
                pass
            book = {
                "rows": [
                    ["LM Tracking Number", "Cancel After Checking", "Arrived Time", "Return 3PL"],
                    ["SPXVN1", "Y", "12/18/2026 09:00", "GHN"],
                    ["SPXVN2", "N", "12/18/2026 10:00", "SPX Express"],
                    ["SPXVN3", "N", "12/18/2026 11:00", "SPX Express"],
                    ["GHN1", "N", "12/18/2026 11:00", "Giao Hàng Nhanh"],
                ],
                "available_sheets": ["sheet1"],
                "date_1904": False,
            }
            appended = []
            book["rows"] = [book["rows"][0] + ["Inbound Type"]] + [
                row + ["Failed Delivery"] for row in book["rows"][1:]]

            def fake_append(session, workbook, target_route, warehouse, orders):
                appended.append((target_route, warehouse, orders))
                return len(orders)

            with (
                patch.object(module.ri_report, "acquire_sites", return_value=("VNDL",)),
                patch.object(module.ri_report, "release_sites"),
                patch.object(module.ri_sheet, "open_session", return_value=nullcontext(Mock())),
                patch.object(module.wms_sessions, "warehouse_scope", return_value=nullcontext()),
                patch.object(module.wms_sessions, "desktop_opener", return_value=Mock()),
                patch.object(module.ri_report, "export_one", return_value=("ri.xlsx", stream.getvalue())) as export_mock,
                patch.object(module, "workbook_members", return_value=None),
                patch.object(module, "read_xlsx", return_value=book),
                patch.object(module, "append_orders", side_effect=fake_append),
            ):
                result = module.run(data_dir, None, "18/12/2026", site="VNDL")

            self.assertTrue(result["ok"])
            self.assertEqual(export_mock.call_count, 1)
            self.assertEqual(
                appended,
                [("wh", "VNDL", ["SPXVN1"]), ("spx", "VNDL", ["SPXVN2", "SPXVN3"])],
            )
            self.assertIn("VNDL: Đã nối 1 đơn WH ngày 18/12/2026 vào PGNH_WHs cột J.", result["message"])
            self.assertIn("VNDL: Đã nối 2 đơn SPX ngày 18/12/2026 vào PGNH_SPX cột J.", result["message"])


if __name__ == "__main__":
    unittest.main()
