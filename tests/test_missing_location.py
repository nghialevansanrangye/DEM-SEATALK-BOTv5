import unittest
from unittest.mock import patch
from dem_bot.ri_location import missing_location
from dem_bot.ri_filter import RiFilterError


class MissingLocationTests(unittest.TestCase):
    def test_month_and_site_not_row_number(self):
        rows = [
            ["VNDL-IMAO-01-01-8-01"],
            ["VNDL-IMBC-01-01-11-01"],
            ["VNDB-IMBC-01-01-12-01"],
            ["", "VNDL-IMBC-01-01-12-01"],
        ]
        self.assertEqual(missing_location(rows, "VNDL", 12), "VNDL-IMBC-01-01-12-01")
        self.assertEqual(missing_location(rows[::-1], "VNDL", 11), "VNDL-IMBC-01-01-11-01")

    def test_vndl_ignores_cell_list(self):
        for rows in (
            [],
            [["VNDL-IMAO-01-01-12-01"]],
            [["VNDL-IMBC-01-01-11-01"]],
            [["VNDL-IMBC-01-01-12-01", "VNDL-IMBC-01-01-12-02"]],
        ):
            self.assertEqual(missing_location(rows, "VNDL", 12), "VNDL-IMBC-01-01-12-01")

    def test_vndl_follows_current_month_including_year_rollover(self):
        for month in range(1, 13):
            with patch("dem_bot.ri_location.current_month", return_value=month):
                self.assertEqual(missing_location([], "VNDL"), f"VNDL-IMBC-01-01-{month}-01")

    def test_vndl_rejects_invalid_month(self):
        for month in (0, 13, "12", True):
            with self.assertRaises(RiFilterError):
                missing_location([], "VNDL", month)

    def test_vndb_still_requires_matching_cell(self):
        with self.assertRaises(RiFilterError):
            missing_location([], "VNDB", 12)
