import unittest

from dem_bot import reconcile_bot as bot


class LocationReportTests(unittest.TestCase):
    def report(self, expected, rows):
        totals = bot.compare_skus(expected, {"DBC"}, rows, "VNDB", 11)
        details = bot.compare(expected, {"DBC"}, rows, "VNDB", 11)
        return bot.report("VNDB", totals, {"DBC"}, 11, sku_totals=True, location_results=details)

    def test_total_and_only_mismatching_locations(self):
        first = "VNDB-DBC-01-02-11-01"
        second = "VNDB-DBC-01-02-11-02"
        text, csv = self.report(
            {(11, "SKU1", first): 4, (11, "SKU1", second): 20},
            [
                {"sku": "SKU1", "location": first, "quantity": 5},
                {"sku": "SKU1", "location": second, "quantity": 20},
            ],
        )
        self.assertIn("Sheet 24 / WMS 25", text)
        self.assertIn(f"{first}: Sheet 4 / WMS 5 — Sheet thiếu 1", text)
        self.assertNotIn(second, text)
        self.assertIn("Qty file,Qty WMS", csv)
        self.assertNotIn(second, csv)

    def test_offsetting_gaps_not_hidden_by_matching_total(self):
        first = "VNDB-DBC-01-02-11-01"
        second = "VNDB-DBC-01-02-11-02"
        text, _ = self.report(
            {(11, "SKU1", first): 4, (11, "SKU1", second): 6},
            [
                {"sku": "SKU1", "location": first, "quantity": 2},
                {"sku": "SKU1", "location": second, "quantity": 8},
            ],
        )
        self.assertIn("Sheet 10 / WMS 10", text)
        self.assertIn("WMS thiếu 2", text)
        self.assertIn("Sheet thiếu 2", text)

    def test_completely_missing_location_and_duplicate_rows(self):
        loc = "VNDB-DBC-01-02-11-01"
        text, _ = self.report({(11, "SKU1", loc): 3}, [])
        self.assertIn("Sheet 3 / WMS 0 — WMS thiếu 3", text)
        text, _ = self.report(
            {},
            [
                {"sku": "SKU2", "location": loc, "quantity": 2},
                {"sku": "SKU2", "location": loc, "quantity": 3},
            ],
        )
        self.assertIn("Sheet 0 / WMS 5 — Sheet thiếu 5", text)
