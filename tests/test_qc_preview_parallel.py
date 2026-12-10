import threading
import unittest
import sqlite3
import tempfile
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from contextlib import contextmanager

from dem_bot.ri_qc import preview_sku_details, CommandError
from dem_bot import ri_qc


class PreviewParallelTests(unittest.TestCase):
    def test_every_qc_command_has_service_handler(self):
        from dem_bot.services import BotServices

        with tempfile.TemporaryDirectory() as directory:
            service = BotServices(
                Path(directory) / "test.db", Path(directory), "test", 50000, 20000000
            )
            qc_commands = {
                entry["id"]
                for entry in service.registry.describe()
                if entry["id"].startswith("ri.qc.")
            }
            self.assertTrue(qc_commands <= set(service._handlers))
            request = service.registry.parse(
                "qc lưu SPXVN1 12_34 2 1 wh 100 | GÃY VỠ | WH ĐÓNG SAI SOP"
            )
            self.assertEqual(request.command_id, "ri.qc.replace")
            self.assertEqual(service._handlers[request.command_id], service._qc)

    def test_receiving_keeps_retrying_until_success(self):
        with closing(sqlite3.connect(":memory:")) as cx:
            ri_qc.initialize(cx)
            draft = dict(id="retry", site="VNDL", state="draft", orders={"A": {}, "B": {}})
            flow = ri_qc.Flow(cx, "test", "desktop", draft)
            visits = []

            def run(api, baskets, awb, order, stage=None):
                if stage == "receiving":
                    visits.append(awb)
                    if awb == "A" and visits.count("A") < 5:
                        raise ri_qc.WmsReadInterrupted("receiving", "get_working_list")

            with (
                patch.object(flow, "run_order", side_effect=run),
                patch.object(threading.Event, "wait", return_value=False),
            ):
                flow.run(None, ["RIB1", "RIB2"])
            self.assertTrue(all(o["done"] for o in draft["orders"].values()))
            self.assertEqual(visits.count("B"), 1)
            self.assertEqual(visits.count("A"), 5)

    def test_independent_readers_overlap_and_close(self):
        barrier = threading.Barrier(3)
        closed = []
        calls = []

        class Connection:
            def ri_qc_request(self, area, action, params=None, body=None):
                self_check = (area, action, body)
                calls.append(self_check)
                barrier.wait(timeout=3)
                return {"retcode": 0, "data": {"sku_id": params["sku_id"]}}

        class Api:
            @contextmanager
            def qc_preview_session(self):
                connection = Connection()
                try:
                    yield connection
                finally:
                    closed.append(connection)

        skus = ["1_1", "2_2", "3_3", "4_4", "5_5", "6_6"]
        result = preview_sku_details(Api(), "QCVNDL1", skus)
        self.assertEqual(set(result), set(skus))
        self.assertEqual(len(closed), 3)
        self.assertEqual(len({id(c) for c in closed}), 3)
        self.assertEqual(calls, [("riqc", "get_qc_sku_info", None)] * 6)

    def test_failed_read_closes_all_connections(self):
        closed = []

        class Api:
            @contextmanager
            def qc_preview_session(self):
                try:
                    yield self
                finally:
                    closed.append(True)

            def ri_qc_request(self, *args, **kwargs):
                raise TimeoutError()

        with self.assertRaises(CommandError):
            preview_sku_details(Api(), "QCVNDL1", ["1_1", "2_2"])
        self.assertEqual(len(closed), 2)
