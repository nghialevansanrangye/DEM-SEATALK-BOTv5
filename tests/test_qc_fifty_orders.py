"""Offline 50-order verification; never connects to WMS."""

import sqlite3
import unittest
from contextlib import closing

from dem_bot.ri_qc import Flow, initialize
from test_ri_qc import FakeWms


class FiftyOrderTests(unittest.TestCase):
    def test_fifty_mixed_orders_complete_without_duplicate_writes(self):
        apis = []
        identities = {}
        events = []
        for i in range(50):
            api = FakeWms()
            api.task, api.asn = f"QCVNDL{i+1}", f"RIVNDL{i+1}"
            apis.append(api)
            for key in (f"SPXVN{i+1}", api.task, api.asn):
                identities[key] = api

        class Router:
            active = None

            def ri_qc_request(self, area, action, params=None, body=None):
                data = body or params or {}
                identity = data.get("task_id") or data.get("inbound_id") or data.get("sheet_id")
                if identity:
                    self.active = identities[identity]
                events.append((area, action, self.active.asn))
                if area == "receiving" and action == "get_working_list":
                    items = [
                        row for api in apis for row in api.handle(area, action, data, {})["list"]
                    ]
                    start = (data["pageno"] - 1) * data["count"]
                    return dict(
                        retcode=0,
                        data=dict(total=len(items), list=items[start : start + data["count"]]),
                    )
                return self.active.ri_qc_request(area, action, params=params, body=body)

        router = Router()
        with closing(sqlite3.connect(":memory:")) as cx:
            initialize(cx)
            draft = dict(id="fifty", site="VNDL", state="draft", orders={})
            flow = Flow(cx, "test", "desktop", draft)
            flow.preview(router, [f"SPXVN{i+1}" for i in range(50)], default_good=True)
            for i, order in enumerate(draft["orders"].values()):
                if i % 3:
                    order["entries"] = [
                        dict(
                            sku="12_34",
                            qty=2 if i % 3 == 1 else 1,
                            kind="wh",
                            quality=1,
                            damage_type=5,
                            damage_degree=10,
                            qc_note="Dame",
                            judge_note="WH",
                        )
                    ]
                    if i % 3 == 2:
                        order["entries"].append(
                            dict(
                                sku="12_34",
                                qty=1,
                                kind="good",
                                quality=0,
                                qc_note="",
                                judge_note="",
                            )
                        )
            flow.save()
            flow.run(router, ["RIBGOOD", "RIBDAME"])
            self.assertTrue(all(order.get("done") for order in draft["orders"].values()))
            for api in apis:
                self.assertEqual(sum(item["qty"] for item in api.received), 2)
                self.assertEqual(len(api.saved), len(api.judged))
                self.assertEqual(len(api.saved), len(api.received))
                for item, received in zip(api.saved, api.received):
                    self.assertEqual(
                        received["device_id"], "RIBDAME" if item["sku_quality"] else "RIBGOOD"
                    )
            first_judge = next(i for i, e in enumerate(events) if e[0] == "judge")
            last_qc = max(i for i, e in enumerate(events) if e[:2] == ("riqc", "complete_qc_task"))
            self.assertGreater(first_judge, last_qc)  # Current code is NOT pipelined.
            before = len(events)
            flow.run(router, ["RIBGOOD", "RIBDAME"])
            self.assertEqual(len(events), before)
