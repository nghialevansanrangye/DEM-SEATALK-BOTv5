"""Exercise both inventory adapters and RI against one real coordinator.

Only the HTTP boundary is simulated; session registry, warehouse cookies,
locks and the DEM compatibility bridge run together.
"""

import json
import threading
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from dem_bot import wms, wms_sessions
from dem_bot.direct_wms import DirectWms
from dem_tool import wms as dem_wms, wms_sessions as dem_sessions
from tests import test_direct_wms as direct_tests


class CrossFeatureTests(unittest.TestCase):
    def setUp(self):
        self.api = DirectWms("cross-feature", lambda: {"nonce": "fresh-nonce"})
        self.addCleanup(self.api.close)
        direct_tests.DirectWmsTests.login(self, self.api)
        wms_sessions.register_warehouse_session(self.api.owner, self.api)
        self.controller = SimpleNamespace(runtime=SimpleNamespace(owner=self.api.owner))
        self.events = []

    def response(self, site, method, url, **kwargs):
        child = self.api._site_transports[site]
        self.assertEqual(wms_sessions.cookie_context(child.cookies())[0], site)
        self.assertTrue(self.api.ready)
        self.events.append((site, urlsplit(url).path))
        if urlsplit(url).path == wms.PATH:
            query = parse_qs(urlsplit(url).query)
            # Session probes deliberately select an empty location.
            rows = (
                []
                if "location_id" in query
                else [
                    {
                        "whs_id": site,
                        "sku_id": "123_456",
                        "zone_id": "DWH",
                        "location_id": site + "-DWH-01-01-11-01",
                        "on_hand_quantity": 1,
                    }
                ]
            )
            return json.dumps(
                {
                    "retcode": 0,
                    "data": {
                        "list": rows,
                        "total": len(rows),
                        "count": 100,
                        "pageno": 1,
                    },
                }
            ).encode()
        return b'{"retcode":0,"data":{}}'

    def test_alternating_qc_dem_bot_report_and_rack_use_correct_warehouse(self):
        token = wms_sessions.request_owner.set(self.api.owner)
        dem_token = dem_sessions.request_owner.set("desktop-client")
        self.addCleanup(wms_sessions.request_owner.reset, token)
        self.addCleanup(dem_sessions.request_owner.reset, dem_token)
        with ExitStack() as stack:
            stack.enter_context(patch.object(dem_sessions, "_controller", self.controller))
            for warehouse, child in self.api._site_transports.items():
                stack.enter_context(
                    patch.object(
                        child,
                        "_request",
                        side_effect=lambda method, url, _site=warehouse, **kwargs: self.response(
                            _site, method, url, **kwargs
                        ),
                    )
                )
            for site in ("VNDB", "VNDL", "VNDB", "VNDL"):
                with wms_sessions.warehouse_scope(site):
                    child = wms_sessions.desktop_opener(site)
                    child.ri_qc_request("riqc", "get_qc_work_list", params={"task_id": "test"})
                    result = wms.fetch(
                        site, wms_sessions.BASE + wms.PATH, 100, 10000, include_locations=True
                    )
                    self.assertTrue(result["locations"][0]["location"].startswith(site + "-"))
                    child.ri_report("list", page=1, start=1, end=2)
                    child.ri_putaway("list", "RIB001")
                with dem_sessions.warehouse_scope(site):
                    result = dem_wms.fetch(
                        site, wms_sessions.BASE + wms.PATH, 100, 10000, include_locations=True
                    )
                    self.assertTrue(result["locations"][0]["location"].startswith(site + "-"))
        self.assertEqual(len([e for e in self.events if e[1].endswith("get_qc_work_list")]), 4)

    def test_bot_can_use_other_warehouse_during_qc_operation(self):
        entered, release, waiting, done = [threading.Event() for _ in range(4)]
        errors = []

        def qc():
            try:
                with self.api.scope("VNDL"):
                    entered.set()
                    if not release.wait(3):
                        raise AssertionError("test timed out")
                    self.assertEqual(self.api._site_transports["VNDL"].site, "VNDL")
                    self.api._site_transports["VNDL"].ri_qc_request(
                        "riqc", "get_qc_work_list", params={"task_id": "test"}
                    )
            except Exception as error:
                errors.append(error)

        def bot():
            try:
                waiting.set()
                with self.api.scope("VNDB"):
                    self.assertEqual(self.api._site_transports["VNDB"].site, "VNDB")
                    self.api._site_transports["VNDB"].ri_putaway("list", "RIB002")
            except Exception as error:
                errors.append(error)
            finally:
                done.set()

        with ExitStack() as stack:
            for warehouse, child in self.api._site_transports.items():
                stack.enter_context(
                    patch.object(
                        child,
                        "_request",
                        side_effect=lambda method, url, _site=warehouse, **kwargs: self.response(
                            _site, method, url, **kwargs
                        ),
                    )
                )
            threads = [threading.Thread(target=qc), threading.Thread(target=bot)]
            threads[0].start()
            self.assertTrue(entered.wait(2))
            threads[1].start()
            try:
                self.assertTrue(waiting.wait(2))
                self.assertTrue(done.wait(2))
            finally:
                release.set()
                for thread in threads:
                    thread.join(3)
            self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
