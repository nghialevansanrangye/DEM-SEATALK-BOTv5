import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot import wms

URL = "https://wms.ssc.shopee.vn" + wms.PATH + "?count=1&zone_id=NRP"


def row(loc, site="VNDL"):
    return dict(
        sku_id="001_02",
        whs_id=site,
        zone_id="NRP",
        location_id=loc,
        on_hand_quantity=2,
        upc_code_list=["000123"],
    )


class Fake:
    def __init__(self, batches):
        self.batches = iter(batches)
        self.urls = []

    def open(self, request, timeout):
        self.urls.append(request.full_url)
        return io.BytesIO(json.dumps(next(self.batches)).encode())


def page(n, rows, total=2):
    return dict(retcode=0, data=dict(pageno=n, list=rows, total=total))


class WmsTests(unittest.TestCase):
    def call(self, batches):
        with patch.dict(os.environ, {"WMS_VNDL_COOKIE": "test-only"}):
            fake = Fake(batches)
            result = wms.fetch("VNDL", URL, 100, 100000, fake)
            return result, fake

    def test_pages_and_locations(self):
        result, fake = self.call([page(1, [row("L1")]), page(2, [row("L2")])])
        self.assertEqual(result["record_count"], 2)
        self.assertEqual(result["rows"][0][5], "4")
        self.assertEqual(result["rows"][0][12], "L1, L2")
        self.assertEqual(result["rows"][0][30], "000123")
        self.assertIn("pageno=2", fake.urls[1])

    def test_wrong_warehouse(self):
        with self.assertRaisesRegex(ValueError, "sai kho"):
            self.call([page(1, [row("L1", "VNDB")])])

    def test_missing_page(self):
        with self.assertRaisesRegex(ValueError, "thiếu trang"):
            self.call([page(1, [row("L1")]), page(2, [])])

    def test_failed_session(self):
        with self.assertRaisesRegex(ValueError, "báo lỗi"):
            self.call([{"retcode": 1}])

    def test_empty(self):
        self.assertEqual(self.call([page(1, [], 0)])[0]["rows"], [])

    def test_repeated_record(self):
        with self.assertRaisesRegex(ValueError, "trùng"):
            self.call([page(1, [row("L1")]), page(2, [row("L1")])])
