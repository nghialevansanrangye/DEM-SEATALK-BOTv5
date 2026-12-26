import tempfile
import json
import time
from pathlib import Path
import unittest
from contextlib import closing, nullcontext
from unittest.mock import Mock, patch

from dem_bot import ri_putaway as rack
from dem_bot.commands import default_registry
from dem_bot.ri_sheet_records import fingerprint

SKU = "123_456"
LOC = "VNDB-DBC-01-02-11-01"
SHEET_HEADERS = ["LM Tracking Number", "Sku", "WMS Qty", "Location_id"]


def snapshot_record(sku=SKU, qty=1, awb="SPX1", row=2):
    return dict(
        title="Damage",
        row=row,
        sku=sku,
        qty=qty,
        location="",
        source_key=awb + "/" + sku,
        workbook_id=rack.ri_sheet.configured_sheet_id("."),
        fingerprint=fingerprint(SHEET_HEADERS, [awb, sku, qty, ""]),
    )


def response(task="PAVNDB2611220102", device="RIB00302", qty=1):
    return {
        "retcode": 0,
        "data": {
            "total": 1,
            "list": [
                {"sku_id": SKU, "received_qty": qty, "putaway_qty": 0, "is_using_unit": False}
            ],
            "extra": {"task_id": task, "device_id": device, "is_onhold": 0},
        },
    }


class RackTests(unittest.TestCase):
    def test_partial_rack_then_refreshed_sheet_resumes_only_remaining_sources(self):
        other = "VNDB-IMBC-01-02-11-01"
        first = snapshot_record(awb="SPX1", qty=2)
        second = snapshot_record(awb="SPX2", qty=3, row=3)
        for replace_completed in (False, True):
            with self.subTest(replace_completed=replace_completed):
                sent, putaway, fail_read = [], 0, True

                def call(operation, *_args, **kwargs):
                    nonlocal putaway, fail_read
                    if operation == "list":
                        if putaway == 2 and fail_read:
                            fail_read = False
                            raise TimeoutError()
                        value = response(qty=5)
                        value["data"]["list"][0]["putaway_qty"] = putaway
                        return value
                    sent.append((kwargs["location"], kwargs["qty"]))
                    putaway += kwargs["qty"]
                    return {"retcode": 0, "data": {"sku_id": SKU}}

                transport = Mock()
                transport.ri_putaway.side_effect = call
                with (
                    tempfile.TemporaryDirectory() as folder,
                    patch.object(
                        rack, "latest_batch", return_value=("VNDB", [first, second])
                    ) as batch,
                    patch.object(rack.ri_sheet, "open_session", return_value=nullcontext(Mock())),
                    patch.object(
                        rack.ri_sheet,
                        "_get",
                        return_value={
                            "values": [
                                SHEET_HEADERS,
                                ["SPX1", SKU, 2, LOC],
                                ["SPX2", SKU, 3, other],
                            ]
                        },
                    ) as read,
                    patch.object(rack.wms_sessions, "warehouse_scope", return_value=nullcontext()),
                    patch.object(rack.wms_sessions, "desktop_opener", return_value=transport),
                ):
                    self.assertFalse(rack.run(folder, "RIB00302")["ok"])
                    # The new export omits the source already racked at LOC.
                    batch.return_value = ("VNDB", [second])
                    if replace_completed:
                        # Equal SKU/Qty at the completed location does not make
                        # a genuinely different source part of the old receipt.
                        batch.return_value = ("VNDB", [snapshot_record(awb="SPX3", qty=2), second])
                        read.return_value["values"][1] = ["SPX3", SKU, 2, LOC]
                    result = rack.run(folder, "RIB00302")
                    self.assertEqual(result["ok"], not replace_completed, result)
                self.assertEqual(sent, [(LOC, 2)] if replace_completed else [(LOC, 2), (other, 3)])

    def test_reused_box_same_sku_qty_does_not_apply_old_source_to_new_task(self):
        task = "PAVNDB2611220102"
        transport = Mock()
        transport.ri_putaway.side_effect = lambda op, *_args, **kw: (
            response(task=task) if op == "list" else {"retcode": 0, "data": {"sku_id": SKU}}
        )
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(self.execute(folder, transport)["ok"])
            task = "PAVNDB2611220103"
            result = self.execute(folder, transport)
            self.assertFalse(result["ok"])
            self.assertIn("task rack cũ", result["message"])
        self.assertEqual(sum(c.args[0] == "submit" for c in transport.ri_putaway.call_args_list), 1)

    def test_reused_box_mixed_old_and_new_sources_uses_only_new_quantity(self):
        old, new = snapshot_record(), snapshot_record(awb="SPX2", row=3, qty=2)
        task, live_qty = "PAVNDB2611220102", 1
        transport = Mock()
        transport.ri_putaway.side_effect = lambda op, *_args, **kw: (
            response(task=task, qty=live_qty)
            if op == "list"
            else {"retcode": 0, "data": {"sku_id": SKU}}
        )
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(rack, "latest_batch", return_value=("VNDB", [old])) as batch,
            patch.object(rack.ri_sheet, "open_session", return_value=nullcontext(Mock())),
            patch.object(
                rack.ri_sheet,
                "_get",
                return_value={
                    "values": [SHEET_HEADERS, ["SPX1", SKU, 1, LOC], ["SPX2", SKU, 2, LOC]]
                },
            ),
            patch.object(rack.wms_sessions, "warehouse_scope", return_value=nullcontext()),
            patch.object(rack.wms_sessions, "desktop_opener", return_value=transport),
        ):
            self.assertTrue(rack.run(folder, "RIB00302")["ok"])
            task, live_qty = "PAVNDB2611220103", 2
            batch.return_value = ("VNDB", [old, new])
            self.assertTrue(rack.run(folder, "RIB00302")["ok"])
            self.assertTrue(rack.run(folder, "RIB00302")["ok"])
        submits = [c for c in transport.ri_putaway.call_args_list if c.args[0] == "submit"]
        self.assertEqual([c.kwargs["qty"] for c in submits], [1, 2])

    def test_mixed_reused_box_still_requires_exact_live_remaining_quantity(self):
        task, live_qty = "PAVNDB2611220102", 1
        transport = Mock()
        transport.ri_putaway.side_effect = lambda op, *_args, **kw: (
            response(task=task, qty=live_qty)
            if op == "list"
            else {"retcode": 0, "data": {"sku_id": SKU}}
        )
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(self.execute(folder, transport)["ok"])
            task, live_qty = "PAVNDB2611220103", 2
            with (
                patch.object(
                    rack,
                    "latest_batch",
                    return_value=("VNDB", [snapshot_record(), snapshot_record(awb="SPX2", row=3)]),
                ),
                patch.object(rack, "sheet_plan", return_value={SKU: {"qty": 1, "location": LOC}}),
                patch.object(rack.wms_sessions, "warehouse_scope", return_value=nullcontext()),
                patch.object(rack.wms_sessions, "desktop_opener", return_value=transport),
            ):
                result = rack.run(folder, "RIB00302")
            self.assertFalse(result["ok"])
            self.assertIn("số lượng chờ WMS không khớp", result["message"])
        self.assertEqual(sum(c.args[0] == "submit" for c in transport.ri_putaway.call_args_list), 1)

    def test_uncertain_submit_keeps_source_bound_to_old_task(self):
        task = "PAVNDB2611220102"

        def request(operation, *_args, **_kwargs):
            if operation == "list":
                return response(task=task)
            raise TimeoutError()

        transport = Mock()
        transport.ri_putaway.side_effect = request
        with tempfile.TemporaryDirectory() as folder:
            self.assertFalse(self.execute(folder, transport)["ok"])
            self.assertFalse(self.execute(folder, transport)["ok"])
            task = "PAVNDB2611220103"
            result = self.execute(folder, transport)
            self.assertFalse(result["ok"])
            self.assertIn("task rack cũ", result["message"])
        self.assertEqual(sum(c.args[0] == "submit" for c in transport.ri_putaway.call_args_list), 1)

    def test_sheet_reads_are_shared_across_skus_in_one_run(self):
        records = [snapshot_record(sku=f"{i}_456", row=2 + i) for i in range(32)]
        cache = {}
        with (
            patch.object(rack.ri_sheet, "open_session", return_value=nullcontext(Mock())),
            patch.object(
                rack.ri_sheet,
                "_get",
                return_value={
                    "values": [SHEET_HEADERS, *[["SPX1", r["sku"], 1, LOC] for r in records]]
                },
            ) as read,
        ):
            for record in records:
                plan = rack.sheet_plan(".", "VNDB", [record], read_cache=cache, all_records=records)
                self.assertEqual(plan, {record["sku"]: {"qty": 1, "location": LOC}})
            self.assertEqual(read.call_count, 2)  # One grid plus one identity-note read per tab.

    def test_sheet_temporary_limit_retries_and_reports_actual_code(self):
        session = Mock()
        session.get.side_effect = [Mock(status_code=429), Mock(status_code=200)]
        with patch.object(rack.ri_sheet.time, "sleep"):
            rack.ri_sheet._get(session, "https://example.invalid")
        self.assertEqual(session.get.call_count, 2)
        session.get.side_effect = None
        session.get.return_value = Mock(status_code=429)
        with patch.object(rack.ri_sheet.time, "sleep"):
            with self.assertRaisesRegex(rack.ri_sheet.RiFilterError, "HTTP 429"):
                rack.ri_sheet._get(session, "https://example.invalid")

    def test_complete_32_sku_snapshot_needs_only_one_read(self):
        transport = Mock()
        data = response()
        data["data"]["total"] = 32
        data["data"]["list"] = [
            dict(sku_id=f"{i}_456", received_qty=1, putaway_qty=0) for i in range(32)
        ]
        transport.ri_putaway.return_value = data
        task, items = rack.working(transport, "VNDB", "RIB00302")
        self.assertEqual(task, "PAVNDB2611220102")
        self.assertEqual(len(items), 32)
        transport.ri_putaway.assert_called_once_with("list", "RIB00302", page=1)

    def test_partial_snapshot_does_not_merge_unstable_pages(self):
        transport = Mock()
        data = response()
        data["data"]["total"] = 32
        transport.ri_putaway.return_value = data
        with self.assertRaisesRegex(rack.PutawayError, "Chưa đọc đủ"):
            rack.working(transport, "VNDB", "RIB00302")
        transport.ri_putaway.assert_called_once_with("list", "RIB00302", page=1)

    def test_duplicate_in_same_snapshot_is_still_rejected(self):
        transport = Mock()
        data = response()
        data["data"]["list"] *= 2
        data["data"]["total"] = 2
        transport.ri_putaway.return_value = data
        with self.assertRaisesRegex(rack.PutawayError, "trùng SKU"):
            rack.working(transport, "VNDB", "RIB00302")

    def test_unlisted_basket_sku_does_not_block_matching_sku(self):
        transport = Mock()
        data = response()
        data["data"]["list"].append(
            {"sku_id": "999_888", "received_qty": 1, "putaway_qty": 0, "is_using_unit": False}
        )
        data["data"]["total"] = 2
        transport.ri_putaway.side_effect = lambda op, *_args, **kw: (
            data if op == "list" else {"retcode": 0, "data": {"sku_id": SKU}}
        )
        with tempfile.TemporaryDirectory() as folder:
            result = self.execute(folder, transport)
        self.assertIn("999_888: bỏ qua", result["message"])
        self.assertIn(SKU + ": WMS xác nhận", result["message"])
        submits = [c for c in transport.ri_putaway.call_args_list if c.args[0] == "submit"]
        self.assertEqual(len(submits), 1)
        self.assertEqual(submits[0].kwargs["sku"], SKU)

    def test_corrected_live_location_is_used_but_wrong_warehouse_rejected(self):
        snapshot = [snapshot_record()]
        for location in (LOC, "VNDL-DBC-01-02-11-01"):
            with (
                patch.object(rack.ri_sheet, "open_session", return_value=nullcontext(Mock())),
                patch.object(
                    rack.ri_sheet,
                    "_get",
                    return_value={"values": [SHEET_HEADERS, ["SPX1", SKU, 1, location]]},
                ),
            ):
                if location == LOC:
                    self.assertEqual(
                        rack.sheet_plan(".", "VNDB", snapshot), {SKU: {"qty": 1, "location": LOC}}
                    )
                else:
                    with self.assertRaises(rack.PutawayError):
                        rack.sheet_plan(".", "VNDB", snapshot)

    def test_blank_destination_names_sku_and_row(self):
        snapshot = [snapshot_record(qty=3, row=134)]
        with (
            patch.object(rack.ri_sheet, "open_session", return_value=nullcontext(Mock())),
            patch.object(
                rack.ri_sheet,
                "_get",
                return_value={"values": [SHEET_HEADERS, *([[]] * 132), ["SPX1", SKU, 3, ""]]},
            ),
        ):
            with self.assertRaisesRegex(rack.PutawayError, "Location_id đích") as caught:
                rack.sheet_plan(".", "VNDB", snapshot)
            self.assertIn(SKU, str(caught.exception))
            self.assertIn("134", str(caught.exception))

    def test_sort_with_identical_sku_qty_resolves_actual_order_location(self):
        snapshot = [snapshot_record(awb="SPX1", row=2)]
        other_location = "VNDB-DMT-01-02-11-01"
        with (
            patch.object(rack.ri_sheet, "open_session", return_value=nullcontext(Mock())),
            patch.object(
                rack.ri_sheet,
                "_get",
                return_value={
                    "values": [
                        SHEET_HEADERS,
                        ["SPX2", SKU, 1, other_location],
                        ["SPX1", SKU, 1, LOC],
                    ]
                },
            ),
        ):
            self.assertEqual(rack.sheet_plan(".", "VNDB", snapshot)[SKU]["location"], LOC)

    def test_duplicate_matching_rows_or_changed_workbook_block_rack(self):
        snapshot = [snapshot_record()]
        with (
            patch.object(rack.ri_sheet, "open_session", return_value=nullcontext(Mock())),
            patch.object(
                rack.ri_sheet,
                "_get",
                return_value={
                    "values": [SHEET_HEADERS, ["SPX1", SKU, 1, LOC], ["SPX1", SKU, 1, LOC]]
                },
            ),
        ):
            with self.assertRaises(rack.PutawayError):
                rack.sheet_plan(".", "VNDB", snapshot)
        with patch.object(rack.ri_sheet, "configured_sheet_id", return_value="different"):
            with self.assertRaises(rack.PutawayError):
                rack.sheet_plan(".", "VNDB", snapshot)

    def test_empty_working_list_explains_missing_task_without_submit(self):
        transport = Mock()
        transport.ri_putaway.return_value = {
            "retcode": 0,
            "data": {"total": 0, "list": [], "extra": None},
        }
        with self.assertRaisesRegex(rack.PutawayError, "chưa trả task Standard Putaway"):
            rack.working(transport, "VNDL", "RIB00122")
        self.assertEqual([c.args[0] for c in transport.ri_putaway.call_args_list], ["list"])

    def test_distinct_task_validation_errors(self):
        for changes, message in [
            ({"task_id": "PAVNDL2611220102"}, "không thuộc kho"),
            ({"device_id": "RIB999"}, "không khớp rổ"),
            ({"is_onhold": 1}, "đang on hold"),
        ]:
            transport = Mock()
            data = response()
            data["data"]["extra"].update(changes)
            transport.ri_putaway.return_value = data
            with self.subTest(changes=changes), self.assertRaisesRegex(rack.PutawayError, message):
                rack.working(transport, "VNDB", "RIB00302")

    def test_legacy_sheet_record_explains_update_not_warehouse_ambiguity(self):
        with tempfile.TemporaryDirectory() as folder:
            reports = Path(folder) / "ri-reports"
            reports.mkdir()
            (reports / "written-VNDB-old.json").write_text(
                json.dumps({"state": "done", "result": {}}), encoding="utf-8"
            )
            with self.assertRaisesRegex(rack.PutawayError, "cập nhật sheet VNDB") as caught:
                rack.latest_batch(folder, "RIB00302", "VNDB")
            self.assertIn("chưa lưu mã rổ", str(caught.exception))

    def test_latest_batch_matches_basket_and_never_uses_older_import(self):
        with tempfile.TemporaryDirectory() as folder:
            reports = Path(folder) / "ri-reports"
            reports.mkdir()
            path = reports / "written-VNDB-new.json"
            path.write_text(
                json.dumps(
                    {
                        "state": "done",
                        "written_at": time.time(),
                        "putaway_rows": [{"box": "RIB00302", "sku": SKU}],
                    }
                ),
                encoding="utf-8",
            )
            site, rows = rack.latest_batch(folder, "RIB00302")
            self.assertEqual((site, rows[0]["sku"]), ("VNDB", SKU))
            with self.assertRaises(rack.PutawayError):
                rack.latest_batch(folder, "RIB99999")
            path.write_text(
                json.dumps({"state": "done", "written_at": time.time(), "putaway_rows": []}),
                encoding="utf-8",
            )
            with self.assertRaises(rack.PutawayError):
                rack.latest_batch(folder, "RIB00302")

    def test_same_sku_splits_by_sheet_locations(self):
        other = "VNDB-IMBC-01-02-11-01"
        snapshot = [snapshot_record(awb="SPX1"), snapshot_record(awb="SPX2", row=3)]
        with (
            patch.object(rack.ri_sheet, "open_session", return_value=nullcontext(Mock())),
            patch.object(
                rack.ri_sheet,
                "_get",
                return_value={
                    "values": [SHEET_HEADERS, ["SPX1", SKU, 1, LOC], ["SPX2", SKU, 1, other]]
                },
            ),
        ):
            plan = rack.sheet_plan(".", "VNDB", snapshot)
            self.assertEqual(plan[SKU]["qty"], 2)
            self.assertEqual(plan[SKU]["allocations"], {LOC: 1, other: 1})

    def test_split_submit_and_resume_without_duplicate(self):
        other = "VNDB-IMBC-01-02-11-01"
        sent = []
        putaway = 0
        fail_read = True

        def call(op, *_args, **kwargs):
            nonlocal putaway, fail_read
            if op == "list":
                if putaway == 2 and fail_read:
                    fail_read = False
                    raise TimeoutError()
                value = response(qty=5)
                value["data"]["list"][0]["putaway_qty"] = putaway
                return value
            sent.append((kwargs["location"], kwargs["qty"]))
            putaway += kwargs["qty"]
            return {"retcode": 0, "data": {"sku_id": SKU}}

        transport = Mock()
        transport.ri_putaway.side_effect = call
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(rack, "latest_batch", return_value=("VNDB", [snapshot_record(qty=5)])),
            patch.object(
                rack,
                "sheet_plan",
                return_value={SKU: {"qty": 5, "location": LOC, "allocations": {LOC: 2, other: 3}}},
            ),
            patch.object(rack.wms_sessions, "warehouse_scope", return_value=nullcontext()),
            patch.object(rack.wms_sessions, "desktop_opener", return_value=transport),
        ):
            self.assertFalse(rack.run(folder, "RIB00302")["ok"])
            self.assertTrue(rack.run(folder, "RIB00302")["ok"])
            self.assertTrue(rack.run(folder, "RIB00302")["ok"])
        self.assertEqual(sent, [(LOC, 2), (other, 3)])

    def test_command(self):
        req = default_registry().parse("rack RIB00302")
        self.assertEqual((req.command_id, req.device_id, req.site), ("ri.rack", "RIB00302", None))
        self.assertEqual(default_registry().parse("rack vndl rib00302").site, "VNDL")

    def test_split_with_decreasing_received_quantity_and_resume(self):
        other = "VNDB-IMBC-01-02-11-01"
        for already_sent in (0, 4):
            with self.subTest(already_sent=already_sent), tempfile.TemporaryDirectory() as folder:
                pending = 5 - already_sent
                sent = []

                def call(op, *_args, **kwargs):
                    nonlocal pending
                    if op == "list":
                        return response(qty=pending)
                    sent.append((kwargs["location"], kwargs["qty"]))
                    pending -= kwargs["qty"]
                    return {"retcode": 0, "data": {"sku_id": SKU}}

                if already_sent:
                    import sqlite3

                    with closing(sqlite3.connect(Path(folder) / "ri-putaway.sqlite3")) as cx:
                        cx.execute(
                            "CREATE TABLE submit_locations (site TEXT, task TEXT, sku TEXT, "
                            "location TEXT, qty INTEGER, state TEXT, PRIMARY KEY(site,task,sku,location))"
                        )
                        cx.execute(
                            "INSERT INTO submit_locations VALUES(?,?,?,?,?,?)",
                            ("VNDB", "PAVNDB2611220102", SKU, LOC, 4, "accepted"),
                        )
                        cx.commit()
                transport = Mock()
                transport.ri_putaway.side_effect = call
                with (
                    patch.object(
                        rack, "latest_batch", return_value=("VNDB", [snapshot_record(qty=5)])
                    ),
                    patch.object(
                        rack,
                        "sheet_plan",
                        return_value={
                            SKU: {"qty": 5, "location": LOC, "allocations": {LOC: 4, other: 1}}
                        },
                    ),
                    patch.object(rack.wms_sessions, "warehouse_scope", return_value=nullcontext()),
                    patch.object(rack.wms_sessions, "desktop_opener", return_value=transport),
                ):
                    self.assertTrue(rack.run(folder, "RIB00302")["ok"])
                self.assertEqual(sent, [(other, 1)] if already_sent else [(LOC, 4), (other, 1)])

    def execute(self, folder, transport, qty=1):
        with (
            patch.object(rack, "latest_batch", return_value=("VNDB", [snapshot_record(qty=qty)])),
            patch.object(rack, "sheet_plan", return_value={SKU: {"qty": qty, "location": LOC}}),
            patch.object(rack.wms_sessions, "warehouse_scope", return_value=nullcontext()),
            patch.object(rack.wms_sessions, "desktop_opener", return_value=transport),
        ):
            return rack.run(folder, "RIB00302")

    def test_success_is_not_submitted_twice(self):
        transport = Mock()
        transport.ri_putaway.side_effect = lambda op, *_args, **kw: (
            response()
            if op == "list"
            else {"retcode": 0, "data": {"sku_id": SKU, "count": 0, "is_box_complete": False}}
        )
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(self.execute(folder, transport)["ok"])
            self.assertTrue(self.execute(folder, transport)["ok"])
        submits = [c for c in transport.ri_putaway.call_args_list if c.args[0] == "submit"]
        self.assertEqual(len(submits), 1)
        self.assertEqual(submits[0].kwargs, dict(sku=SKU, location=LOC, qty=1))

    def test_uncertain_submit_stops_and_never_retries(self):
        transport = Mock()

        def call(op, *_args, **_kwargs):
            if op == "list":
                return response()
            raise TimeoutError()

        transport.ri_putaway.side_effect = call
        with tempfile.TemporaryDirectory() as folder:
            self.assertFalse(self.execute(folder, transport)["ok"])
            self.assertFalse(self.execute(folder, transport)["ok"])
        self.assertEqual(sum(c.args[0] == "submit" for c in transport.ri_putaway.call_args_list), 1)

    def test_qty_mismatch_never_submits(self):
        transport = Mock()
        transport.ri_putaway.return_value = response()
        with tempfile.TemporaryDirectory() as folder:
            self.assertFalse(self.execute(folder, transport, qty=2)["ok"])
        self.assertTrue(all(c.args[0] == "list" for c in transport.ri_putaway.call_args_list))

    def test_changed_task_never_submits(self):
        transport = Mock()
        transport.ri_putaway.side_effect = [response(), response(task="PAVNDB2611220103")]
        with tempfile.TemporaryDirectory() as folder:
            self.assertFalse(self.execute(folder, transport)["ok"])
        self.assertEqual(transport.ri_putaway.call_count, 2)

    def test_wrong_warehouse_or_basket_rejected(self):
        for body in (response(task="PAVNDL2611220102"), response(device="RIB99999")):
            transport = Mock()
            transport.ri_putaway.return_value = body
            with self.assertRaises(rack.PutawayError):
                rack.working(transport, "VNDB", "RIB00302")

    def test_live_sheet_must_match_snapshot(self):
        snapshot = [{"title": "Damage", "row": 2, "sku": SKU, "qty": 1, "location": LOC}]
        session = Mock()
        with (
            patch.object(rack.ri_sheet, "open_session", return_value=nullcontext(session)),
            patch.object(
                rack.ri_sheet,
                "_get",
                side_effect=[
                    {"values": [["Sku", "WMS Qty", "Location_id"]]},
                    {"values": [[SKU, 2, LOC]]},
                ],
            ),
        ):
            with self.assertRaises(rack.PutawayError):
                rack.sheet_plan(".", "VNDB", snapshot)

    def test_invalid_quantities(self):
        for value in (True, -1, "NaN", "1.2", None, float("inf")):
            with self.subTest(value=value), self.assertRaises(rack.PutawayError):
                rack.quantity(value)
