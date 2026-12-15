import tempfile
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from dem_bot import ri_sheet
from dem_bot.ri_filter import FilteredRi as RawFilteredRi, RiFilterError


def ri_fixture(headers, rows, *counts):
    # Real exports contain immutable return/order identity; minimal old mocks
    # omitted it because file-level deduplication never inspected these fields.
    headers, rows = list(headers), [list(row) for row in rows]
    for name, value in [
        ("Return ASN", "ASN"),
        ("Sku Quality", "Damage"),
        ("LM Tracking Number", "SPX"),
    ]:
        if name not in headers:
            headers.append(name)
            for index, row in enumerate(rows):
                row.append(value + str(index) if name != "Sku Quality" else value)
    return RawFilteredRi(headers, rows, *counts)


class TemplateAlignmentTests(unittest.TestCase):
    def test_reads_only_data_row_alignment(self):
        response = {
            "sheets": [
                {
                    "data": [
                        {
                            "rowData": [
                                {
                                    "values": [
                                        {
                                            "effectiveFormat": {
                                                "horizontalAlignment": "CENTER",
                                                "verticalAlignment": "MIDDLE",
                                                "numberFormat": {"type": "DATE"},
                                                "backgroundColor": {"red": 1},
                                            }
                                        },
                                        {},
                                        {"effectiveFormat": {"horizontalAlignment": "RIGHT"}},
                                    ]
                                }
                            ]
                        }
                    ]
                }
            ]
        }
        with patch.object(ri_sheet, "_get", return_value=response) as get:
            result = ri_sheet._template_alignments(Mock(), "base", "Damage")
        self.assertEqual(
            result,
            [
                {"horizontalAlignment": "CENTER", "verticalAlignment": "MIDDLE"},
                {},
                {"horizontalAlignment": "RIGHT"},
            ],
        )
        self.assertEqual(get.call_args.kwargs["ranges"], "'Damage'!A2:AV2")


class RiSheetTests(unittest.TestCase):
    def setUp(self):
        self.alignment_reader = patch.object(ri_sheet, "_template_alignments", return_value=[])
        self.alignments = self.alignment_reader.start()
        self.addCleanup(self.alignment_reader.stop)
        self.note_reader = patch.object(ri_sheet, "read_notes", return_value={})
        self.notes = self.note_reader.start()
        self.addCleanup(self.note_reader.stop)

    def test_mixed_damage_missing_is_one_batch_for_each_warehouse(self):
        for site in ("VNDL", "VNDB"):
            with self.subTest(site=site):
                headers = [
                    "LM Tracking Number",
                    "Sku",
                    "WMS Qty",
                    "Actual Qty",
                    "Retail Model",
                    "Value left (%)",
                    "Damage ratio",
                    "Location_id",
                    "DEM type",
                    "Type",
                    "Thanh lý/ đền bù",
                ]
                source = ri_fixture(
                    ["SKU", "Received Qty", "QC Remark", "Box ID", "Location"],
                    [
                        [
                            "001",
                            "2",
                            "BỂ NẮP 25% : WH ĐÓNG ĐÚNG SOP",
                            "RIB00302",
                            site + "-RS-01-01-1-01",
                        ],
                        ["001", "3", "MẤT XÁC 0% : WH ĐÓNG ĐÚNG SOP", "RIB00302", ""],
                    ],
                    2,
                    2,
                )
                session = Mock()
                session.__enter__ = Mock(return_value=session)
                session.__exit__ = Mock(return_value=False)
                session.post.return_value.status_code = 200
                metadata = {
                    "sheets": [
                        {
                            "properties": {
                                "sheetId": tab[0],
                                "title": tab[1],
                                "gridProperties": {"rowCount": 100},
                            }
                        }
                        for tab in (ri_sheet.TABS[site], ri_sheet.MISSING_TABS[site])
                    ]
                }
                loc = site + "-IMBC-01-01-11-01"
                with (
                    tempfile.TemporaryDirectory() as folder,
                    patch("dem_bot.ri_location.current_month", return_value=11),
                    patch.object(ri_sheet, "read_filtered", return_value=source),
                    patch.object(ri_sheet, "open_session", return_value=session),
                    patch.object(
                        ri_sheet,
                        "_get",
                        side_effect=[
                            metadata,
                            {"values": [headers]},
                            {"values": [["unused"]]},
                            {"values": [headers]},
                        ]
                        + ([{"values": [[loc]]}] if site == "VNDB" else []),
                    ) as get,
                ):
                    result = ri_sheet.append_report(folder, site, b"mixed")
                    self.assertEqual(
                        (result["count"], result["wms_qty"], result["sku_count"]), (2, "5", 1)
                    )
                    requests = session.post.call_args.kwargs["json"]["requests"]
                    inserts = [
                        r["insertDimension"]["range"] for r in requests if "insertDimension" in r
                    ]
                    self.assertEqual(
                        [r["sheetId"] for r in inserts],
                        [ri_sheet.TABS[site][0], ri_sheet.MISSING_TABS[site][0]],
                    )
                    self.assertTrue(all(r["endIndex"] - r["startIndex"] == 1 for r in inserts))
                    missing_updates = {
                        r["updateCells"]["start"]["columnIndex"]: r["updateCells"]["rows"]
                        for r in requests
                        if "updateCells" in r
                        and r["updateCells"]["start"]["sheetId"] == ri_sheet.MISSING_TABS[site][0]
                    }
                    self.assertEqual(
                        missing_updates[7][0]["values"][0]["userEnteredValue"], {"stringValue": loc}
                    )
                    self.assertEqual(
                        missing_updates[8][0]["values"][0]["userEnteredValue"],
                        {"stringValue": "Missing"},
                    )
                    self.assertEqual(
                        missing_updates[9][0]["values"][0]["userEnteredValue"],
                        {"stringValue": "MẤT XÁC"},
                    )
                    disposition = "Đền bù" if site == "VNDL" else "Thanh lí"
                    disposition_updates = [
                        r["updateCells"]
                        for r in requests
                        if "updateCells" in r and r["updateCells"]["start"]["columnIndex"] == 10
                    ]
                    self.assertEqual(len(disposition_updates), 2)
                    for update in disposition_updates:
                        self.assertEqual(
                            update["rows"][0]["values"][0]["userEnteredValue"],
                            {"stringValue": disposition},
                        )
                    if site == "VNDB":
                        self.assertIn("A%3AAV", get.call_args.args[1])
                    else:
                        self.assertEqual(get.call_count, 4)
                    journal = next((Path(folder) / "ri-reports").glob("written-*.json"))
                    snapshot = json.loads(journal.read_text(encoding="utf-8"))
                    self.assertEqual(len(snapshot["putaway_rows"]), 2)
                    self.assertTrue(
                        all(row["box"] == "RIB00302" for row in snapshot["putaway_rows"])
                    )
                    self.assertEqual(snapshot["putaway_rows"][1]["location"], loc)
                    self.assertEqual(snapshot["putaway_rows"][1]["row"], 2)
                    get.side_effect = [metadata, {"values": [headers]}, {"values": [["unused"]]}, {"values": [headers]}] + ([{"values": [[loc]]}] if site == "VNDB" else [])
                    replay = ri_sheet.append_report(folder, site, b"mixed")
                    self.assertEqual(replay["count"], 0)
                    self.assertEqual(len(replay["conflicts"]), 2)
                    snapshot = json.loads(journal.read_text(encoding="utf-8"))
                    self.assertEqual(snapshot["putaway_rows"], [])
                    self.assertEqual(len(snapshot["records"]), 2)
                    session.post.assert_called_once()

    def test_missing_invalid_location_never_writes(self):
        site = "VNDB"
        headers = [
            "LM Tracking Number",
            "Sku",
            "WMS Qty",
            "Actual Qty",
            "Retail Model",
            "Value left (%)",
            "Damage ratio",
            "Location_id",
        ]
        source = ri_fixture(["QC Remark"], [["MẤT XÁC 0% : WH ĐÓNG ĐÚNG SOP"]], 1, 1)
        metadata = {
            "sheets": [
                {
                    "properties": {
                        "sheetId": ri_sheet.MISSING_TABS[site][0],
                        "title": ri_sheet.MISSING_TABS[site][1],
                        "gridProperties": {"rowCount": 100},
                    }
                }
            ]
        }
        for location in ("", "VNDL-IMBC-01-01-11-01"):
            session = Mock()
            session.__enter__ = Mock(return_value=session)
            session.__exit__ = Mock(return_value=False)
            with (
                tempfile.TemporaryDirectory() as folder,
                patch.object(ri_sheet, "read_filtered", return_value=source),
                patch.object(ri_sheet, "open_session", return_value=session),
                patch.object(
                    ri_sheet,
                    "_get",
                    side_effect=[metadata, {"values": [headers]}, {"values": [[location]]}],
                ),
            ):
                with self.assertRaises(RiFilterError):
                    ri_sheet.append_report(folder, site, b"missing")
                session.post.assert_not_called()

    def test_missing_classification_keeps_other_remarks_in_damage(self):
        rows = [
            ["MẤT XÁC 0% : WH ĐÓNG ĐÚNG SOP"],
            [" mất xác 0 %: wh đóng đúng sop "],
            ["MẤT XÁC 10% : WH ĐÓNG ĐÚNG SOP"],
            ["BỂ NẮP 0% : WH ĐÓNG ĐÚNG SOP"],
            [""],
        ]
        groups = dict(ri_sheet.split_missing(RawFilteredRi(["QC Remark"], rows, 5, 5)))
        self.assertEqual(groups["missing"].rows, rows[:3])
        self.assertEqual(groups["damage"].rows, rows[3:])

    def test_missing_remark_does_not_require_percentage_or_sop(self):
        rows = [["MẤT XÁC"], [" mất   xác "], ["MẤT XÁC : khác SOP"], ["BỂ NẮP"]]
        groups = dict(ri_sheet.split_missing(RawFilteredRi(["QC Remark"], rows, 4, 4)))
        self.assertEqual(groups["missing"].rows, rows[:3])
        self.assertEqual(groups["damage"].rows, rows[3:])

    def test_totals_count_unique_skus_and_all_quantities(self):
        self.assertEqual(
            ri_sheet.summarize(
                ["Sku", "WMS Qty"], [["001", "2"], ["001", "3"], ["002", 0], ["003", ""]]
            ),
            {"wms_qty": "5", "sku_count": 3},
        )

    def test_empty_filter_does_not_write(self):
        with (
            patch.object(ri_sheet, "read_filtered", return_value=ri_fixture([], [], 10, 2)),
            patch.object(ri_sheet, "open_session") as opening,
        ):
            self.assertEqual(ri_sheet.append_report(".", "VNDB", b"x")["count"], 0)
            opening.assert_not_called()

    @patch("dem_bot.ri_sheet_mapping.datetime")
    def test_append_preserves_formula_column_and_replay(self, clock):
        self.alignments.return_value = [
            {"horizontalAlignment": "CENTER", "verticalAlignment": "MIDDLE"},
            {"horizontalAlignment": "LEFT"},
            {"horizontalAlignment": "RIGHT"},
        ]
        from datetime import datetime, timezone, timedelta

        clock.now.return_value = datetime(2026, 11, 20, tzinfo=timezone(timedelta(hours=7)))
        headers = [
            "LM Tracking Number",
            "Sku",
            "WMS Qty",
            "Actual Qty",
            "Retail Model",
            "Value left (%)",
            "Damage ratio",
            "=ARRAYFORMULA(...)",
            "date",
            "Date",
        ]
        source = ri_fixture(
            [
                "LM Tracking Number",
                "SKU",
                "Received Qty",
                "Purchase Type",
                "Damage Percentage",
                "Received Time",
            ],
            [["0001", "0002", "0", "Consignment", "100%", "46345.6195833"]],
            1,
            1,
        )
        session = Mock()
        session.__enter__ = Mock(return_value=session)
        session.__exit__ = Mock(return_value=False)
        session.post.return_value.status_code = 200
        metadata = {
            "sheets": [
                {
                    "properties": {
                        "sheetId": 268903609,
                        "title": ri_sheet.TABS["VNDB"][1],
                        "gridProperties": {"rowCount": 100},
                    }
                }
            ]
        }
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(ri_sheet, "read_filtered", return_value=source),
            patch.object(ri_sheet, "open_session", return_value=session),
            patch.object(ri_sheet, "_get", side_effect=[metadata, {"values": [headers, ["old"]]}]),
        ):
            result = ri_sheet.append_report(folder, "VNDB", b"file")
            self.assertEqual(result["start"], 3)
            with patch.object(ri_sheet, "_get", side_effect=[metadata, {"values": [headers, ["old"]]}]):
                preview = ri_sheet.append_report(folder, "VNDB", b"file", filters={"done": "11/12/2026"}, restore=True, preview=True)
            self.assertTrue(preview["preview"])
            self.assertEqual(preview["restored_count"], 1)
            session.post.assert_called_once()
            requests = session.post.call_args.kwargs["json"]["requests"]
            self.assertEqual(requests[0]["insertDimension"]["range"]["startIndex"], 2)
            columns = [r["updateCells"]["start"]["columnIndex"] for r in requests[1:]]
            self.assertNotIn(7, columns)
            for request in requests[1:]:
                update = request["updateCells"]
                if update["start"]["columnIndex"] in (5, 6):
                    self.assertEqual(
                        update["rows"][0]["values"][0]["userEnteredFormat"]["numberFormat"][
                            "pattern"
                        ],
                        "0%",
                    )
                if update["start"]["columnIndex"] in (8, 9):
                    cell = update["rows"][0]["values"][0]
                    self.assertEqual(cell["userEnteredValue"], {"numberValue": 46346})
                    self.assertEqual(
                        cell["userEnteredFormat"]["numberFormat"],
                        {"type": "DATE", "pattern": "mm/dd/yyyy"},
                    )
            self.assertEqual(
                requests[1]["updateCells"]["rows"][0]["values"][0]["userEnteredValue"],
                {"stringValue": "0001"},
            )
            for request in requests[1:4]:
                update = request["updateCells"]
                expected = self.alignments.return_value[update["start"]["columnIndex"]]
                for key, value in expected.items():
                    self.assertEqual(
                        update["rows"][0]["values"][0]["userEnteredFormat"][key], value
                    )
                    self.assertIn("userEnteredFormat." + key, update["fields"])
            # Replays now reread Sheet instead of trusting a stale done receipt.
            with patch.object(ri_sheet, "_get", side_effect=[metadata, {"values": [headers, ["old"]]}]):
                replay = ri_sheet.append_report(folder, "VNDB", b"file")
            self.assertEqual(replay["count"], 0)
            self.assertEqual(len(replay["conflicts"]), 1)
            session.post.assert_called_once()

    def test_overlapping_filters_and_reexports_reuse_business_record(self):
        headers = [
            "LM Tracking Number",
            "Sku",
            "WMS Qty",
            "Actual Qty",
            "Retail Model",
            "Value left (%)",
            "Damage ratio",
        ]
        source = ri_fixture(["SKU", "Received Qty"], [["001", "2"]], 1, 1)
        session = Mock()
        session.__enter__ = Mock(return_value=session)
        session.__exit__ = Mock(return_value=False)
        session.post.return_value.status_code = 200
        metadata = {
            "sheets": [
                {
                    "properties": {
                        "sheetId": 268903609,
                        "title": ri_sheet.TABS["VNDB"][1],
                        "gridProperties": {"rowCount": 100},
                    }
                }
            ]
        }

        def read(_session, _url, **options):
            if "fields" in options:
                return metadata
            rows = (
                ri_sheet.map_to_sheet(source, headers, site="VNDB") if session.post.called else []
            )
            return {"values": [headers, *rows]}

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(ri_sheet, "read_filtered", return_value=source) as filtering,
            patch.object(ri_sheet, "open_session", return_value=session),
            patch.object(ri_sheet, "_get", side_effect=read),
        ):
            first = ri_sheet.append_report(folder, "VNDB", b"file")
            self.assertEqual(first["count"], 1)
            for day in ("19/11/2026", "20/11/2026"):
                result = ri_sheet.append_report(folder, "VNDB", b"new-export", done_date=day)
                filtering.assert_called_with(b"new-export", "VNDB", done_date=day)
                self.assertEqual((result["count"], result["existing_count"]), (0, 1))
            self.assertEqual(session.post.call_count, 3)
            for call in session.post.call_args_list[1:]:
                self.assertTrue(all(r["updateCells"]["fields"] == "note" for r in call.kwargs["json"]["requests"]))

    def test_uncertain_write_is_not_repeated(self):
        headers = [
            "LM Tracking Number",
            "Sku",
            "WMS Qty",
            "Actual Qty",
            "Retail Model",
            "Value left (%)",
            "Damage ratio",
        ]
        source = ri_fixture(["SKU"], [["1"]], 1, 1)
        session = Mock()
        session.__enter__ = Mock(return_value=session)
        session.__exit__ = Mock(return_value=False)
        session.post.side_effect = TimeoutError()
        metadata = {
            "sheets": [
                {
                    "properties": {
                        "sheetId": 268903609,
                        "title": ri_sheet.TABS["VNDB"][1],
                        "gridProperties": {"rowCount": 100},
                    }
                }
            ]
        }
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(ri_sheet, "read_filtered", return_value=source),
            patch.object(ri_sheet, "open_session", return_value=session),
            patch.object(ri_sheet, "_get", side_effect=[metadata, {"values": [headers]}]),
        ):
            for _ in range(2):
                with self.assertRaises(RiFilterError):
                    ri_sheet.append_report(folder, "VNDB", b"file")
            session.post.assert_called_once()
