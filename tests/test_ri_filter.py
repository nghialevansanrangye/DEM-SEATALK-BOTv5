import unittest

from dem_bot.ri_filter import RiFilterError, filter_rows as filter_with_box


def filter_rows(values, site):
    # Existing location tests use populated boxes; box-specific cases below
    # call the production function directly.
    if values and isinstance(values[0], list):
        width = len(values[0])
        values = [values[0] + ["Box ID"]] + [
            row + [""] * max(0, width - len(row)) + ["BOX1"] for row in values[1:]
        ]
    result = filter_with_box(values, site)
    result.headers = result.headers[:-1]
    result.rows = [row[:-1] for row in result.rows]
    return result


class RiFilterTests(unittest.TestCase):
    def test_return_3pl_combines_with_date_quality_and_box(self):
        headers = ["Sku Quality", "Box ID", "Done Time", "Return 3PL"]
        rows = [
            ["Damage", "B", "11/19/2026 23:59", carrier]
            for carrier in ("SPX Express", "Giao Hàng Nhanh", "GHN - Hàng Cồng Kềnh", "Other", "")
        ]
        excluded = [
            ["Good", "B", "11/19/2026", "SPX Express"],
            ["Damage", "", "11/19/2026", "SPX Express"],
            ["Damage", "B", "11/20/2026", "SPX Express"],
        ]
        for site in ("VNDB", "VNDL"):
            for carrier, expected in [("SPX", rows[:1]), ("GHN", rows[1:3]), (None, rows)]:
                result = filter_with_box(
                    [headers, *rows, *excluded], site, "19/11/2026", return_3pl=carrier
                )
                self.assertEqual(result.rows, expected)
        normalized = ["Damage", "B", "11/19/2026", " spx   EXPRESS "]
        self.assertEqual(
            filter_with_box([headers, normalized], "VNDB", "19/11/2026", return_3pl="SPX").rows,
            [normalized],
        )
        for values in ([headers[:-1]], [headers + ["Return 3PL"]]):
            with self.assertRaises(RiFilterError):
                filter_with_box(values, "VNDB", "19/11/2026", return_3pl="GHN")
        for carrier, day in [("OTHER", "19/11/2026"), ("SPX", None)]:
            with self.assertRaises(RiFilterError):
                filter_with_box([headers], "VNDB", day, return_3pl=carrier)

    def test_requested_done_day_replaces_location_and_ignores_time(self):
        headers = ["Sku Quality", "Location", "Box ID", "Done Time"]
        rows = [
            ["Damage", "OTHER", "B1", "11/19/2026 00:00:00"],
            ["Damage", "OTHER", "B2", "2026-11-19T23:59:59"],
            ["Damage", "", "B3", "11/20/2026 00:00:00"],
            ["Good", "", "B4", "11/19/2026"],
            ["Damage", "", "", "11/19/2026"],
            ["Damage", "", "B5", ""],
        ]
        for site in ("VNDB", "VNDL"):
            self.assertEqual(filter_with_box([headers, *rows], site, "19/11/2026").rows, rows[:2])
            self.assertEqual(filter_with_box([headers, *rows], site, "20/11/2026").rows, rows[2:3])

    def test_done_time_required_location_optional_and_invalid_dates_fail(self):
        headers = ["Sku Quality", "Box ID", "Done Time"]
        self.assertEqual(
            len(
                filter_with_box([headers, ["Damage", "B", "11/19/2026"]], "VNDB", "19/11/2026").rows
            ),
            1,
        )
        for day in ("31/11/2026", "19/11/26"):
            with self.assertRaises(RiFilterError):
                filter_with_box([headers], "VNDB", day)
        for values in (
            [["Sku Quality", "Box ID", "Location"]],
            [headers, ["Damage", "B", "invalid"]],
            [headers + ["Done Time"]],
        ):
            with self.assertRaises(RiFilterError):
                filter_with_box(values, "VNDB", "19/11/2026")

    def test_month_first_source_does_not_swap_ambiguous_dates(self):
        headers = ["Sku Quality", "Box ID", "Done Time"]
        rows = [
            ["Damage", "B1", "11/12/2026 11:59:59 PM"],
            ["Damage", "B2", "12/11/2026 00:00:00"],
            ["Damage", "B3", "1/2/2026 8:00 AM"],
        ]
        for requested, expected in [
            ("12/11/2026", rows[:1]),
            ("11/12/2026", rows[1:2]),
            ("02/01/2026", rows[2:]),
        ]:
            self.assertEqual(filter_with_box([headers, *rows], "VNDB", requested).rows, expected)
        with self.assertRaises(RiFilterError):
            filter_with_box([headers, ["Damage", "B", "19/11/2026"]], "VNDB", "19/11/2026")

    def test_excel_serial_done_time_supports_both_epochs(self):
        from datetime import date

        for epoch, flag in ((date(1899, 12, 30), False), (date(1904, 1, 1), True)):
            serial = (date(2026, 11, 19) - epoch).days + 0.99999
            values = [["Sku Quality", "Box ID", "Done Time"], ["Damage", "B", str(serial)]]
            self.assertEqual(
                len(filter_with_box(values, "VNDB", "19/11/2026", date_1904=flag).rows), 1
            )

    def test_both_only_rs_only_blank_and_neither_for_each_warehouse(self):
        for site in ("VNDL", "VNDB"):
            rs = f"{site}-RS-01-01-1-01"
            other = f"{site}-DBC-01-01-11-01"
            for locations, expected in (
                ([rs, "", other], [rs, ""]),
                ([rs, other], [rs]),
                (["", other], [""]),
                ([other], []),
            ):
                with self.subTest(site=site, locations=locations):
                    rows = [["Sku Quality", "Location"]] + [["Damage", loc] for loc in locations]
                    result = filter_rows(rows, site)
                    self.assertEqual([row[1] for row in result.rows], expected)

    def test_quality_and_location_conditions_both_apply(self):
        result = filter_rows(
            [
                ["SKU Quality", "Location"],
                ["Good", ""],
                ["Good", "VNDL-RS-01-01-1-01"],
                ["", ""],
                ["Damage", "VNDB-RS-01-01-1-01"],
                ["Damage", "VNDL-RS-01-01-11-01"],
                ["Damage", "VNDL-RS-01-01-1-01"],
                ["Damage", ""],
            ],
            "VNDL",
        )
        self.assertEqual(result.source_count, 7)
        self.assertEqual(result.damage_count, 4)
        self.assertEqual(result.rows, [["Damage", "VNDL-RS-01-01-1-01"], ["Damage", ""]])

    def test_all_columns_order_duplicates_and_identifiers_are_preserved(self):
        headers = ["Tracking", "Location", "Qty", "Sku Quality", "Name"]
        row = ["00001234567890123456", "", 2, "Damage", "Original name"]
        source = [headers, row, row.copy()]
        result = filter_rows(source, "VNDB")
        self.assertEqual(result.values, source)
        result.rows[0][0] = "changed"
        self.assertEqual(source[1][0], "00001234567890123456")

    def test_normalize_filter_comparison_without_changing_source_values(self):
        row = [" Damage ", " vndl-rs-01-01-1-01 "]
        result = filter_rows([[" Sku  Quality ", " LOCATION "], row], "VNDL")
        self.assertEqual(result.rows, [row])

    def test_missing_trailing_location_and_none_are_blank(self):
        result = filter_rows([["SKU Quality", "Location"], ["Damage"], ["Damage", None]], "VNDB")
        self.assertEqual(result.rows, [["Damage", ""], ["Damage", None]])

    def test_empty_result_keeps_header_and_is_not_an_error(self):
        headers = ["Sku Quality", "Location"]
        for values in ([headers], [headers, ["Good", ""]], [headers, ["", ""]]):
            result = filter_rows(values, "VNDL")
            self.assertEqual(result.values, [headers])

    def test_missing_duplicate_or_extra_columns_fail_instead_of_guessing(self):
        for values in (
            [],
            [["Quality", "Location"]],
            [["Sku Quality", "Location", "Location"]],
            [["Sku Quality", "Location"], ["Damage", "", "unexpected"]],
        ):
            with self.subTest(values=values), self.assertRaises(RiFilterError):
                filter_rows(values, "VNDL")
        with self.assertRaises(RiFilterError):
            filter_rows([["Sku Quality", "Location"]], "OTHER")

    def test_box_id_must_be_present_for_both_warehouses(self):
        for site in ("VNDL", "VNDB"):
            rows = [
                ["Sku Quality", "Location", "Box ID"],
                ["Damage", "", "BOX1"],
                ["Damage", "", ""],
                ["Damage", "", None],
                ["Damage", "", "   "],
                ["Damage", ""],
                ["Damage", f"{site}-RS-01-01-1-01", "BOX2"],
            ]
            self.assertEqual(len(filter_with_box(rows, site).rows), 2)
        with self.assertRaises(RiFilterError):
            filter_with_box([["Sku Quality", "Location"], ["Damage", ""]], "VNDL")
