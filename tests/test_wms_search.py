import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot import wms_search

URL = (
    "https://wms.ssc.shopee.vn"
    + wms_search.wms.PATH
    + "?count=20&pageno=1&zone_id=NRP&include_batch=N"
)


class SearchTests(unittest.TestCase):
    def test_month_segment_not_other_numbers(self):
        self.assertEqual(wms_search.month_from_location("VNDL-DBC-02-01-4-01"), 4)
        self.assertEqual(wms_search.month_from_location("VNDL-DBC-4-04-5-04"), 5)
        self.assertEqual(wms_search.month_from_location("VNDL-DBC-02-01-12-01"), 12)
        self.assertIsNone(wms_search.month_from_location("VNDL-DBC-02-01-13-01"))
        self.assertIsNone(wms_search.month_from_location("INVALID"))

    def test_wrong_warehouse_rejected(self):
        with self.assertRaisesRegex(ValueError, "không thuộc kho"):
            wms_search.normalize_scopes("VNDL", ["VNDB-DBC-02-01-4-01"])

    def test_empty_and_duplicate_scopes(self):
        with self.assertRaises(ValueError):
            wms_search.normalize_scopes("VNDL", [])
        self.assertEqual(wms_search.normalize_scopes("VNDL", ["nrp", "NRP"]), [("NRP", "NRP")])

    def test_zone_and_precise_location_union_keeps_input_config(self):
        calls = []

        def fake(site, url, *args, **kwargs):
            zone = parse_qs(urlsplit(url).query)["zone_id"][0]
            calls.append(zone)
            locs = (
                ["VNDL-NRP-01-01-1-01"]
                if zone == "NRP"
                else ["VNDL-DBC-02-01-4-01", "VNDL-DBC-02-01-5-01"]
            )
            return dict(
                record_count=len(locs),
                pages=1,
                locations=[
                    dict(
                        sku="SKU", name="Product", location=loc, zone=zone, quantity=2, barcodes=[]
                    )
                    for loc in locs
                ],
            )

        with (
            patch.dict(os.environ, {"COMPANY_API_VNDL_URL": URL}),
            patch.object(wms_search.wms, "fetch", side_effect=fake),
        ):
            result = wms_search.search("VNDL", ["NRP", "VNDL-DBC-02-01-4-01"], 100, 10000)
            self.assertEqual(os.environ["COMPANY_API_VNDL_URL"], URL)
        self.assertEqual(calls, ["NRP", "DBC"])
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["rows"][1]["month"], 4)

    def test_duplicate_zone_not_fetched_twice(self):
        with (
            patch.dict(os.environ, {"COMPANY_API_VNDL_URL": URL}),
            patch.object(
                wms_search.wms, "fetch", return_value=dict(record_count=0, pages=1, locations=[])
            ) as fetch,
        ):
            wms_search.search("VNDL", ["DBC", "VNDL-DBC-02-01-4-01"], 100, 10000)
            self.assertEqual(fetch.call_count, 1)

    def test_full_zone_clears_saved_sku_and_location_and_reads_every_page(self):
        endpoint = (
            URL.replace("count=20", "count=1").replace("pageno=1", "pageno=9")
            + "&sku_upc_code=111_222&location_id=VNDL-NRP-01-01-4-01"
        )
        queries = []
        locations = ["VNDL-DWH-01-01-4-01", "VNDL-DWH-02-01-4-02"]

        class Pages:
            def open(self, request, timeout):
                query = parse_qs(urlsplit(request.full_url).query)
                queries.append(query)
                page = int(query["pageno"][0])
                record = dict(
                    sku_id="111_222" if page == 1 else "999_888",
                    whs_id="VNDL",
                    zone_id="DWH",
                    location_id=locations[page - 1],
                    on_hand_quantity=page,
                    upc_code_list=[],
                )
                payload = dict(
                    retcode=0,
                    data=dict(pageno=page, count=1, total=2, list=[record]),
                )
                return io.BytesIO(json.dumps(payload).encode())

        with patch.dict(
            os.environ,
            {"COMPANY_API_VNDL_URL": endpoint, "WMS_VNDL_COOKIE": "test-only"},
        ):
            result = wms_search.search("VNDL", ["DWH"], 100, 10000, opener=Pages(), force=True)
            self.assertEqual(os.environ["COMPANY_API_VNDL_URL"], endpoint)

        self.assertEqual([query["pageno"] for query in queries], [["1"], ["2"]])
        for query in queries:
            self.assertEqual(query["zone_id"], ["DWH"])
            self.assertNotIn("sku_upc_code", query)
            self.assertNotIn("location_id", query)
        self.assertEqual(result["pages"], 2)
        self.assertEqual(result["scanned_records"], 2)
        self.assertEqual([row["location"] for row in result["rows"]], locations)
        self.assertEqual([row["sku"] for row in result["rows"]], ["111_222", "999_888"])

    def test_unconfigured_site_is_not_silently_substituted(self):
        with patch.dict(os.environ, {"COMPANY_API_VNDB_URL": ""}):
            with self.assertRaisesRegex(ValueError, "VNDB"):
                wms_search.search("VNDB", ["NRP"], 100, 10000)

    def test_direct_sku_removes_default_zone_and_filters_optional_location(self):
        payload = dict(
            record_count=2,
            pages=1,
            locations=[
                dict(sku="128_172", location="VNDL-DBC-02-01-4-01", zone="DBC"),
                dict(sku="128_172", location="VNDL-NRP-01-01-5-01", zone="NRP"),
            ],
        )
        with (
            patch.dict(os.environ, {"COMPANY_API_VNDL_URL": URL}),
            patch.object(wms_search.wms, "fetch", return_value=payload) as fetch,
        ):
            result = wms_search.search("VNDL", [], 100, 10000, sku_upc_code="128_172")
            self.assertEqual(result["count"], 2)
            self.assertEqual(fetch.call_count, 1)
            query = parse_qs(urlsplit(fetch.call_args.args[1]).query)
            self.assertNotIn("zone_id", query)
            self.assertEqual(query["sku_upc_code"], ["128_172"])
            result = wms_search.search(
                "VNDL", ["VNDL-DBC-02-01-4-01"], 100, 10000, sku_upc_code="128_172"
            )
            self.assertEqual(result["count"], 1)
            self.assertEqual(result["rows"][0]["month"], 4)
