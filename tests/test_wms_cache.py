import os
import sys
import unittest
import threading
import io
import json
import gzip
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot import wms

URL = "https://wms.ssc.shopee.vn" + wms.PATH + "?count=20&zone_id=NRP&pageno=1&include_batch=N"


def result():
    return dict(
        rows=[["SKU"]],
        locations=[dict(sku="SKU")],
        record_count=1,
        count=1,
        pages=1,
        source="WMS",
        zone="NRP",
    )


class CacheTests(unittest.TestCase):
    def setUp(self):
        wms._CACHE.clear()
        self.env = patch.dict(
            os.environ, {"WMS_VNDL_COOKIE": "fixture-one", "WMS_VNDB_COOKIE": "fixture-two"}
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()
        wms._CACHE.clear()

    def test_repeated_calls_and_input_search_share_cache(self):
        with patch.object(wms, "_fetch_uncached", return_value=result()) as remote:
            a = wms.fetch("VNDL", URL, 100, 10000)
            b = wms.fetch(
                "VNDL", URL.replace("count=20", "count=100"), 100, 10000, include_locations=True
            )
        self.assertEqual(remote.call_count, 1)
        self.assertFalse(a["cached"])
        self.assertTrue(b["cached"])
        self.assertNotIn("locations", a)
        self.assertIn("locations", b)

    def test_sessions_and_warehouses_are_separate(self):
        with patch.object(wms, "_fetch_uncached", return_value=result()) as remote:
            wms.fetch("VNDL", URL, 100, 10000)
            wms.fetch("VNDB", URL, 100, 10000)
            with patch.dict(os.environ, {"WMS_VNDL_COOKIE": "new-session"}):
                wms.fetch("VNDL", URL, 100, 10000)
        self.assertEqual(remote.call_count, 3)

    def test_concurrent_same_zone_has_one_remote_call(self):
        started = threading.Event()
        release = threading.Event()

        def remote(*a, **k):
            started.set()
            release.wait(2)
            return result()

        with (
            patch.object(wms, "_fetch_uncached", side_effect=remote) as request,
            ThreadPoolExecutor(max_workers=4) as pool,
        ):
            first = pool.submit(wms.fetch, "VNDL", URL, 100, 10000)
            self.assertTrue(started.wait(1))
            others = [pool.submit(wms.fetch, "VNDL", URL, 100, 10000) for _ in range(3)]
            release.set()
            for f in [first, *others]:
                self.assertEqual(f.result(timeout=3)["count"], 1)
            self.assertEqual(request.call_count, 1)

    def test_refresh_failure_preserves_valid_old_cache(self):
        with patch.object(wms, "_fetch_uncached", return_value=result()):
            wms.fetch("VNDL", URL, 100, 10000)
        with patch.object(wms, "_fetch_uncached", side_effect=ValueError("expired")):
            with self.assertRaisesRegex(ValueError, "expired"):
                wms.fetch("VNDL", URL, 100, 10000, force=True)
        self.assertTrue(wms.fetch("VNDL", URL, 100, 10000)["cached"])

    def test_cached_results_still_obey_row_limit(self):
        with patch.object(wms, "_fetch_uncached", return_value=result()):
            wms.fetch("VNDL", URL, 100, 10000)
        with self.assertRaises(ValueError):
            wms.fetch("VNDL", URL, 0, 10000)


class TransferTests(unittest.TestCase):
    def test_100_page_request_adapts_to_server_20_and_decodes_gzip(self):
        requests = []

        def row(n):
            return dict(
                sku_id="SKU",
                location_id="L" + str(n),
                whs_id="VNDL",
                zone_id="NRP",
                on_hand_quantity=1,
                upc_code_list=[],
            )

        pages = [
            dict(
                retcode=0, data=dict(count=20, total=21, pageno=1, list=[row(n) for n in range(20)])
            ),
            dict(retcode=0, data=dict(count=20, total=21, pageno=2, list=[row(20)])),
        ]

        class Fake:
            def open(self, req, timeout):
                requests.append(req.full_url)
                response = io.BytesIO(gzip.compress(json.dumps(pages.pop(0)).encode()))
                response.headers = {"Content-Encoding": "gzip"}
                return response

        with (
            patch.dict(os.environ, {"WMS_VNDL_COOKIE": "test", "WMS_PAGE_SIZE": "100"}),
            patch.object(wms, "build_opener", return_value=Fake()),
        ):
            data = wms._fetch_uncached("VNDL", URL, 100, 100000)
        self.assertIn("count=100", requests[0])
        self.assertIn("count=20", requests[1])
        self.assertIn("pageno=2", requests[1])
        self.assertEqual(data["record_count"], 21)


class RecoveryTests(unittest.TestCase):
    def test_transient_network_error_retries_same_page(self):
        attempts = []

        class Fake:
            def open(self, req, timeout):
                attempts.append(req.full_url)
                if len(attempts) == 1:
                    raise wms.URLError("temporary")
                return io.BytesIO(
                    json.dumps(
                        dict(retcode=0, data=dict(count=20, total=0, pageno=1, list=[]))
                    ).encode()
                )

        with (
            patch.dict(os.environ, {"WMS_VNDL_COOKIE": "fixture"}),
            patch.object(wms.time, "sleep"),
        ):
            data = wms._fetch_uncached("VNDL", URL, 100, 10000, opener=Fake())
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(data["record_count"], 0)

    def test_forbidden_not_retried(self):
        class Fake:
            calls = 0

            def open(self, req, timeout):
                self.calls += 1
                raise wms.HTTPError(req.full_url, 403, "Forbidden", {}, None)

        remote = Fake()
        with patch.dict(os.environ, {"WMS_VNDL_COOKIE": "fixture"}):
            with self.assertRaisesRegex(ValueError, "403"):
                wms._fetch_uncached("VNDL", URL, 100, 10000, opener=remote)
        self.assertEqual(remote.calls, 1)

    def test_wrong_warehouse_cookie_stops_before_request(self):
        with (
            patch.dict(os.environ, {"WMS_VNDL_COOKIE": "setting_whs=VNDB"}),
            patch.object(wms, "build_opener") as remote,
        ):
            with self.assertRaisesRegex(ValueError, "VNDB"):
                wms._fetch_uncached("VNDL", URL, 100, 10000)
        remote.assert_not_called()
