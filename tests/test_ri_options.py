import itertools
import unittest

from dem_bot.commands import CommandError, default_registry
from dem_bot.ri_filter import RiFilterError, filter_rows


class OptionalRiTests(unittest.TestCase):
    def test_all_31_filter_combinations_do_not_add_unrequested_conditions(self):
        headers = ["Sku Quality", "Box ID", "Location", "Done Time", "Return 3PL"]
        options = [
            ("quality", "damage"),
            ("box", "co"),
            ("loc", "RS"),
            ("done", "19/11/2026"),
            ("3pl", "SPX"),
        ]
        for site in ("VNDB", "VNDL"):
            possibilities = [
                ("Good", "Damage"),
                ("", "B1"),
                ("OTHER", f"{site}-RS-01-01-1-01"),
                ("11/20/2026 00:00", "11/19/2026 23:59"),
                ("Giao Hàng Nhanh", "SPX Express"),
            ]
            bits = list(itertools.product((0, 1), repeat=5))
            rows = [[possibilities[i][bit] for i, bit in enumerate(flags)] for flags in bits]
            for mask in bits[1:]:
                filters = dict(option for option, enabled in zip(options, mask) if enabled)
                expected = [
                    row
                    for row, flags in zip(rows, bits)
                    if flags[0] and all(not enabled or flags[i] for i, enabled in enumerate(mask))
                ]
                with self.subTest(site=site, filters=filters):
                    self.assertEqual(
                        filter_rows([headers, *rows], site, filters=filters).rows, expected
                    )

    def test_order_independent_commands_and_aliases(self):
        tokens = ["quality=Damage", "box=có", "loc=RS,trống", "done=19/11/2026", "3pl=GHN,SPX"]
        expected = {
            "quality": "damage",
            "box": "co",
            "loc": "RS,TRONG",
            "done": "19/11/2026",
            "3pl": "GHN,SPX",
        }
        for order in itertools.permutations(tokens):
            request = default_registry().parse("cập nhật sheet VNDB " + " ".join(order))
            self.assertEqual(request.site, "VNDB")
            self.assertEqual(request.filters, expected)
        request = default_registry().parse("cập nhật sheet return_3pl=SPX")
        self.assertEqual(request.filters, {"3pl": "SPX"})
        self.assertIsNone(request.done_date)
        self.assertIsNone(default_registry().parse("cập nhật sheet").filters)

    def test_missing_unused_columns_do_not_block_filtering(self):
        values = [
            ["Return 3PL", "Sku Quality"],
            ["SPX Express", "Damage"],
            ["Giao Hàng Nhanh", "Damage"],
            ["GHN - Hàng Cồng Kềnh", "Damage"],
        ]
        self.assertEqual(filter_rows(values, "VNDB", filters={"3pl": "GHN"}).rows, values[2:])
        self.assertEqual(filter_rows(values, "VNDB", filters={"3pl": "GHN,SPX"}).rows, values[1:])
        with self.assertRaises(RiFilterError):
            filter_rows(values, "VNDB", filters={"box": "co"})
        with self.assertRaises(RiFilterError):
            filter_rows([["Box ID", "Box ID"]], "VNDB", filters={"box": "co"})

    def test_blank_box_locations_and_exact_location(self):
        loc = "VNDB-DBC-01-01-11-01"
        values = [
            ["Box ID", "Location", "SKU", "Sku Quality"],
            ["", "", "1", "Damage"],
            ["B", "VNDB-RS-01-01-1-01", "2", "Damage"],
            ["", loc, "3", "Damage"],
        ]
        self.assertEqual(
            filter_rows(values, "VNDB", filters={"box": "trong"}).rows, [values[1], values[3]]
        )
        self.assertEqual(filter_rows(values, "VNDB", filters={"loc": "RS,TRONG"}).rows, values[1:3])
        self.assertEqual(filter_rows(values, "VNDB", filters={"loc": loc}).rows, values[3:])

    def test_bad_filters_fail_closed(self):
        for suffix in (
            "done=31/11/2026",
            "3pl=OTHER",
            "box=maybe",
            "loc=",
            "quality=",
            "quality=Good",
            "quality=damage quality=good",
            "loc=RS location=trong",
            "done=19/11/2026 SPX",
            "box=co;delete",
        ):
            with self.subTest(suffix=suffix), self.assertRaises(CommandError):
                default_registry().parse("cập nhật sheet " + suffix)
        with self.assertRaises(RiFilterError):
            filter_rows([["Sku Quality"]], "VNDB", filters={})

    def test_unknown_column_is_validated_against_the_workbook(self):
        request = default_registry().parse("cập nhật sheet unknown=x")
        with self.assertRaisesRegex(RiFilterError, "unknown"):
            filter_rows([["Sku Quality"], ["Damage"]], "VNDL", filters=request.filters)

    def test_received_time_names_and_command_from_user(self):
        for name in ("Received Time", "received_time", "received", '"Received Time"'):
            request = default_registry().parse(
                f"cập nhật sheet VNDL box=RIB00122,RIB00124 {name}=06/12/2026 3pl=SPX"
            )
            self.assertEqual(request.site, "VNDL")
            self.assertEqual(
                request.filters,
                {"box": "RIB00122,RIB00124", "received": "06/12/2026", "3pl": "SPX"},
            )
        request = default_registry().parse("cập nhật sheet VNDB 7 ngày Received Time=06/12/2026")
        self.assertEqual(request.export_days, 7)
        self.assertEqual(request.filters, {"received": "06/12/2026"})

    def test_received_filters_its_own_column_without_reading_done_time(self):
        headers = ["Sku Quality", "Box ID", "Received Time", "Done Time", "Return 3PL"]
        rows = [
            ["Damage", "RIB00122", "12/6/2026 14:00", "-", "SPX Express"],
            ["Damage", "RIB00124", "46362.5", "invalid", "SPX Express"],
            ["Damage", "RIB00122", "12/5/2026 14:00", "12/6/2026", "SPX Express"],
            ["Damage", "RIB00122", "-", "12/6/2026", "SPX Express"],
            ["Good", "RIB00122", "12/6/2026", "-", "SPX Express"],
        ]
        for site in ("VNDL", "VNDB"):
            request = default_registry().parse(
                f"cập nhật sheet {site} box=RIB00122,RIB00124 Received Time=06/12/2026 3pl=SPX"
            )
            self.assertEqual(
                filter_rows([headers, *rows], site, filters=request.filters).rows, rows[:2]
            )
        with self.assertRaises(RiFilterError):
            filter_rows([headers, *rows], "VNDL", filters={"done": "06/12/2026"})

    def test_generic_columns_are_exact_and_all_conditions_apply(self):
        headers = [
            "Sku Quality",
            "Status",
            "Operator",
            "SKU",
            "Received Qty",
            "PMS/FBS Barcode List",
        ]
        rows = [
            ["Damage", "Done", "Nguyễn Văn A", "00123", "2", "ABC-1"],
            ["Damage", "Done", "Nguyễn Văn A", "001230", "2", "ABC-1"],
            ["Damage", "Pending", "Nguyễn Văn A", "00123", "2", "ABC-1"],
            ["Good", "Done", "Nguyễn Văn A", "00123", "2", "ABC-1"],
        ]
        request = default_registry().parse(
            'cập nhật sheet Status=Done Operator="Nguyễn Văn A" SKU=00123 '
            "Received Qty=2 PMS/FBS Barcode List=ABC-1"
        )
        self.assertEqual(
            filter_rows([headers, *rows], "VNDL", filters=request.filters).rows, rows[:1]
        )

    def test_generic_dates_support_serial_epochs_and_date_headers(self):
        from datetime import date

        for epoch, flag in ((date(1899, 12, 30), False), (date(1904, 1, 1), True)):
            serial = str((date(2026, 12, 6) - epoch).days + 0.75)
            headers = ["Sku Quality", "Received Time", "Expiration Date", "Status"]
            rows = [
                ["Damage", serial, "2026-12-06", "Done"],
                ["Damage", "invalid", "invalid", "Pending"],
            ]
            for text in (
                "received=06/12/2026 Expiration Date=06/12/2026 Status=Done",
                "Status=Done Expiration Date=06/12/2026 received=06/12/2026",
            ):
                filters = default_registry().parse("cập nhật sheet " + text).filters
                self.assertEqual(
                    filter_rows([headers, *rows], "VNDB", filters=filters, date_1904=flag).rows,
                    rows[:1],
                )

    def test_generic_filters_reject_ambiguous_columns_dates_and_syntax(self):
        for suffix in (
            "received=31/11/2026",
            "received=6/12/2026",
            "Received Time=06/12/26",
            "received=06/12/2026 Received Time=06/12/2026",
            'Operator="unfinished',
            'Status=""',
            "Status=Done trailing",
            "Status=Done=Other",
        ):
            with self.subTest(suffix=suffix), self.assertRaises(CommandError):
                default_registry().parse("cập nhật sheet " + suffix)
        for headers in (
            ["Sku Quality", "Status", "Status"],
            ["Sku Quality", "Received Time", "received_time"],
        ):
            filters = {"status": "Done"} if "Status" in headers else {"received": "06/12/2026"}
            with self.assertRaises(RiFilterError):
                filter_rows([headers], "VNDL", filters=filters)
        with self.assertRaisesRegex(RiFilterError, "received time"):
            filter_rows(
                [["Sku Quality", "Received Time"], ["Damage", "invalid"]],
                "VNDL",
                filters={"received": "06/12/2026"},
            )

    def test_one_or_multiple_baskets_keep_damage_and_other_conditions(self):
        headers = ["Sku Quality", "Box ID", "Done Time", "Return 3PL"]
        rows = [
            ["Damage", box, "11/19/2026 12:00", "SPX Express"]
            for box in ("RIB00122", "RIB00124", "RIB00126", "RIB00128", "RIB001220")
        ]
        rows += [
            ["Good", "RIB00122", "11/19/2026", "SPX Express"],
            ["Damage", "RIB00122", "11/20/2026", "SPX Express"],
            ["Damage", "RIB00124", "11/19/2026", "Giao Hàng Nhanh"],
        ]
        for boxes, expected in [
            ("RIB00122", rows[:1]),
            ("RIB00122,RIB00124", rows[:2]),
            ("RIB00122,RIB00124,RIB00126,RIB00128", rows[:4]),
        ]:
            request = default_registry().parse(
                "cập nhật sheet box=" + boxes + " done=19/11/2026 3pl=SPX"
            )
            for site in ("VNDB", "VNDL"):
                self.assertEqual(
                    filter_rows([headers, *rows], site, filters=request.filters).rows, expected
                )
        request = default_registry().parse("cập nhật sheet box=rib00124,RIB00122,rib00124")
        self.assertEqual(request.filters, {"box": "RIB00122,RIB00124"})
        result = filter_rows([headers, *rows], "VNDB", filters={"box": "RIB00122"})
        self.assertEqual(result.rows, [rows[0], rows[6]])
        with self.assertRaises(RiFilterError):
            filter_rows([["Box ID"], ["RIB00122"]], "VNDB", filters={"box": "RIB00122"})
        with self.assertRaises(RiFilterError):
            filter_rows([headers, *rows], "VNDB", filters={"quality": "good"})
