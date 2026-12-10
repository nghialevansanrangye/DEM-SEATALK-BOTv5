import unittest
from unittest.mock import patch
from datetime import date, datetime, timezone, timedelta

from dem_bot.ri_filter import FilteredRi, RiFilterError
from dem_bot.ri_sheet_mapping import map_to_sheet


class RiSheetMappingTests(unittest.TestCase):
    def test_current_quarter_and_fixed_damage_fields(self):
        data = FilteredRi(["SKU"], [["123"]], 1, 1)
        headers = [
            "Quarter",
            "Before/ After OB",
            "Investigating/ Confirmed DEM",
            "DEM type",
            "Thanh lý/ đền bù",
        ]
        for month, year, expected in [
            (11, 2026, "Q4.2026"),
            (1, 2027, "Q1.2027"),
            (4, 2027, "Q2.2027"),
            (7, 2027, "Q3.2027"),
        ]:
            with self.subTest(month=month), patch("dem_bot.ri_sheet_mapping.datetime") as clock:
                clock.now.return_value = datetime(
                    year, month, 1, tzinfo=timezone(timedelta(hours=7))
                )
                self.assertEqual(
                    map_to_sheet(data, headers),
                    [[expected, "After Outbound", "Confirmed DEM", "Damaged", "Thanh lí"]],
                )
                clock.now.assert_called_once_with(timezone(timedelta(hours=7)))

    def test_type_is_text_before_first_percentage(self):
        issues = [
            "RÁCH VỎ BAO BÌ 0% : WH ĐÓNG ĐÚNG SOP",
            "BỂ NẮP 25.5% : ghi chú 100%",
            "XÌ CHẢY 12,5 % : ghi chú",
            "",
            "Không có phần trăm",
        ]
        data = FilteredRi(["QC Remark"], [[v] for v in issues], 5, 5)
        self.assertEqual(
            map_to_sheet(data, ["Type", "Issue"]),
            [
                [kind, issue]
                for kind, issue in zip(["RÁCH VỎ BAO BÌ", "BỂ NẮP", "XÌ CHẢY", "", ""], issues)
            ],
        )

    def test_remark_and_issue_both_use_qc_remark(self):
        data = FilteredRi(["QC Remark", "Remark"], [["BỂ NẮP", "khác"], ["", "không lấy"]], 2, 2)
        self.assertEqual(map_to_sheet(data, ["Issue", "Remark"]), [["BỂ NẮP", "BỂ NẮP"], ["", ""]])

    @patch("dem_bot.ri_sheet_mapping.datetime")
    def test_order_damage_issue_and_current_date(self, clock):
        clock.now.return_value = datetime(2026, 11, 20, tzinfo=timezone(timedelta(hours=7)))
        data = FilteredRi(
            ["Original Order SN", "Damage Type", "QC Remark", "Received Time"],
            [
                ["00123", "Physical Damage - WH Error", "BỂ NẮP", "2026-11-17 10:30:00"],
                ["", None, "", ""],
            ],
            2,
            2,
        )
        self.assertEqual(
            map_to_sheet(data, ["SN/ORDER", "Detail reasons", "Issue", "Date"]),
            [["00123", "Physical Damage - WH Error", "BỂ NẮP", 46346], ["", "", "", 46346]],
        )
        headers = [""] * 26
        headers[0], headers[25] = "date", "Date"
        headers[21] = "SN/ORDER"
        mapped = map_to_sheet(data, headers)
        self.assertEqual(mapped[0][0], 46346)
        self.assertEqual(mapped[0][21], "00123")
        self.assertEqual(mapped[0][25], 46346)

    def test_order_header_for_both_sites_not_blank_column_position(self):
        data = FilteredRi(["Original Order SN"], [["00123"]], 1, 1)
        for site in ("VNDL", "VNDB"):
            headers = [""] * 22
            self.assertEqual(map_to_sheet(data, headers, site=site)[0][21], "")
            headers[21] = "SN/ORDER"
            self.assertEqual(map_to_sheet(data, headers, site=site)[0][21], "00123")
            self.assertEqual(map_to_sheet(data, ["SN/ORDER"], site=site), [["00123"]])

    @patch("dem_bot.ri_sheet_mapping.datetime")
    def test_both_date_columns_ignore_received_time(self, clock):
        clock.now.return_value = datetime(2026, 11, 20, tzinfo=timezone(timedelta(hours=7)))
        headers = [""] * 26
        headers[0], headers[25] = "date", "Date"
        for value in ("46345.6195833", 46345.6195833, "11/19/2026 14:52:12", "2026-11-19T14:52:12"):
            mapped = map_to_sheet(FilteredRi(["Received Time"], [[value]], 1, 1), headers)
            self.assertEqual((mapped[0][0], mapped[0][25]), (46346, 46346))
        serial = (date(2026, 11, 19) - date(1904, 1, 1)).days + 0.5
        mapped = map_to_sheet(FilteredRi(["Received Time"], [[serial]], 1, 1, True), headers)
        self.assertEqual((mapped[0][0], mapped[0][25]), (46346, 46346))
        for value in ("", None, "bad date"):
            mapped = map_to_sheet(FilteredRi(["Received Time"], [[value]], 1, 1), headers)
            self.assertEqual((mapped[0][0], mapped[0][25]), (46346, 46346))

    def test_fixed_reasons_and_sku_price(self):
        data = FilteredRi(["Sku Price", "Reasons"], [["12500", "other"]], 1, 1)
        self.assertEqual(
            map_to_sheet(data, ["Reasons", "IB price"]), [["Damage from RR/FD source", "12500"]]
        )

    def test_location_id_is_not_copied_from_ri(self):
        data = FilteredRi(["Location"], [["VNDL-RS-01-01-1-01"]], 1, 1)
        self.assertEqual(map_to_sheet(data, ["Location_id"]), [[""]])

    def test_retail_model_uses_purchase_type(self):
        data = FilteredRi(["Purchase Type", "Business Type"], [["Consignment", "SBS"]], 1, 1)
        self.assertEqual(map_to_sheet(data, ["Retail Model"]), [["Consignment"]])

    def test_received_quantity_overrides_return_and_preserves_zero(self):
        data = FilteredRi(
            ["Return Qty", "Received Qty", "Damage Percentage"], [[1, 0, "100%"]], 1, 1
        )
        self.assertEqual(
            map_to_sheet(
                data, ["WMS Qty", "Actual Qty", "Damage ratio", "Value left (%)", "GAP", "IB price"]
            ),
            [[0, 0, 1.0, 0.0, "", ""]],
        )

    def test_percentages_and_missing_values(self):
        data = FilteredRi(["Damage Percentage"], [["25%"], ["0%"], [""], [None], [0.6]], 5, 5)
        self.assertEqual(
            map_to_sheet(data, ["Damage ratio", "Value left (%)", "WMS Qty"]),
            [[0.25, 0.75, ""], [0, 1, ""], ["", "", ""], ["", "", ""], [0.6, 0.4, ""]],
        )

    def test_identifiers_remain_text_and_unknown_columns_stay_blank(self):
        data = FilteredRi(["SKU", "Follow Up Remark"], [["0000123", "WH ĐÓNG SAI SOP"]], 1, 1)
        self.assertEqual(
            map_to_sheet(data, ["Sku", "SOP", "Retail Model", "Amount"]),
            [["0000123", "WH ĐÓNG SAI SOP", "", ""]],
        )

    def test_invalid_percentage_is_not_guessed(self):
        for value in ["100", "bad", "NaN", "-1%", "101%"]:
            with self.subTest(value=value), self.assertRaises(RiFilterError):
                map_to_sheet(FilteredRi(["Damage Percentage"], [[value]], 1, 1), ["Value left (%)"])
