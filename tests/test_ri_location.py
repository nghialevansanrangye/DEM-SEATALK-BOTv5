import unittest

from dem_bot.ri_location import carrier_group, resolve_location
from dem_bot.ri_filter import RiFilterError


class RiLocationTests(unittest.TestCase):
    def test_full_vietnamese_carrier_uses_cell_list(self):
        rows = [["VNDB-DRT-01-02-11-01", ">=70% damage", "Outright", "Tháng 11"]]
        for carrier in ("Giao Hàng Nhanh", "giao hàng nhanh", "Giao Hang Nhanh"):
            self.assertEqual(
                resolve_location(rows, "VNDB", carrier, "Outright", "100%", 11), rows[0][0]
            )
        self.assertEqual(carrier_group("SPX / Giao Hàng Nhanh"), "")

    def test_month_carrier_model_and_damage(self):
        rows = [
            ["VNDL-DBC-01-01-11-01", ">=70% damage", "Fulfillment & Consignment", "Tháng 11"],
            ["VNDL-DBC-02-01-11-01", "<70% damage", "Fulfillment & Consignment", "Tháng 11"],
            ["VNDL-DRT-01-01-11-01", ">=70% damage", "Fulfillment & Consignment", "Tháng 11"],
            ["VNDL-DBC-01-01-12-01", ">=70% damage", "Fulfillment & Consignment", "Tháng 12"],
        ]
        self.assertEqual(
            resolve_location(rows, "VNDL", "SPX", "Consignment", "70%", 11), rows[0][0]
        )
        self.assertEqual(
            resolve_location(rows, "VNDL", "SPX", "Consignment", "69%", 11), rows[1][0]
        )
        self.assertEqual(
            resolve_location(rows, "VNDL", "GHN", "Fulfillment", "100%", 11), rows[2][0]
        )
        self.assertEqual(
            resolve_location(rows, "VNDL", "SPX", "Consignment", "100%", 12), rows[3][0]
        )
        self.assertEqual(resolve_location(rows, "VNDL", "SPX", "Outright", "100%", 11), rows[0][0])
        self.assertEqual(resolve_location(rows, "VNDL", "SPX", "", "100%", 11), rows[0][0])
        self.assertEqual(resolve_location(rows, "VNDB", "SPX", "Consignment", "100%", 11), "")
        self.assertEqual(resolve_location(rows, "VNDL", "SPX", "Consignment", "100%", 1), "")

    def test_ambiguous_cells_fail(self):
        rows = [
            ["VNDB-DBC-01-02-11-01", ">=70% damage", "Outright", "Tháng 11"],
            ["VNDB-DBC-01-02-11-02", ">=70% damage", "Outright", "Tháng 11"],
        ]
        with self.assertRaises(RiFilterError):
            resolve_location(rows, "VNDB", "SPX", "Outright", "80%", 11)

    def test_carrier_groups(self):
        for source, expected in [
            ("SPX", "DBC"),
            (" spx express ", "DBC"),
            ("GHN", "DRT"),
            ("GHN Express", "DRT"),
            ("OTHER", ""),
            ("", ""),
            (None, ""),
            ("SPX/GHN", ""),
            ("NOTSPX", ""),
        ]:
            with self.subTest(source=source):
                self.assertEqual(carrier_group(source), expected)
