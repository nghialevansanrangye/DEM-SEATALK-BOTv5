import copy
import json
import sqlite3
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from contextlib import nullcontext, closing
from pathlib import Path
from unittest.mock import patch

from dem_bot import ri_qc
from dem_bot.commands import CommandError, default_registry


class FakeWms:
    """Stateful fake: writes change later reads, with optional lost response."""

    def __init__(self, site="VNDL"):
        self.site = site
        self.task, self.asn = "QC" + site + "1", "RI" + site + "1"
        self.saved, self.judged, self.received, self.calls = [], [], [], []
        self.lose = None
        self.mapped = False
        self.dates = {"production_date": 0, "expiration_date": 0}

    def ri_qc_request(self, area, action, params=None, body=None):
        self.calls.append((area, action, copy.deepcopy(body or params)))
        data = self.handle(area, action, params or {}, body or {})
        if action == self.lose:
            self.lose = None
            raise TimeoutError("lost response")
        return dict(retcode=0, message="success", data=data)

    def listing(self, items):
        return dict(total=len(items), list=items)

    def plan(self):
        result = []
        for i, saved in enumerate(self.saved):
            sku = "99_99" if self.mapped else saved["sku_id"]
            result.append(
                dict(
                    sku_id=sku,
                    qc_item_no="JS" + str(i),
                    sku_quality=saved["sku_quality"],
                    damage_type=saved.get("damage_type", 0),
                    damage_degree=saved.get("damage_degree", 0),
                    is_judged=0,
                    is_shortage=False,
                    is_abnormal_sku=False,
                    actual_sku_id_and_qty_list=[
                        saved["sku_id"] + "(" + str(saved["batch_qty"]) + ")"
                    ],
                )
            )
        return result

    def handle(self, area, action, p, b):
        if area == "riqc":
            if action == "scan_sheet_id":
                return self.listing([dict(asn=self.asn, return_tn=p["sheet_id"])])
            if action == "search_asn":
                return dict(
                    task_id=self.task, check_config=[], must_return_reason=0, actual_return_reason=0
                )
            if action == "get_qc_work_list":
                good = sum(s["batch_qty"] for s in self.saved if s["sku_quality"] == 0)
                dame = sum(s["batch_qty"] for s in self.saved if s["sku_quality"] == 1)
                return self.listing(
                    [
                        dict(
                            sku_id="12_34",
                            sku_name="Sản phẩm thử",
                            qc_qty=good + dame,
                            good_qty=good,
                            damage_qty=dame,
                        )
                    ]
                )
            if action == "get_qc_sku_info":
                return dict(
                    sku_id="12_34", receivable_qty=2, lifecycle=getattr(self, 'lifecycle', 0), **self.dates, is_using_unit=False
                )
            if action == "save_qc_batch":
                self.saved.append(b)
                return dict(goto_judge=True, actual_return_reason=0)
            if action == "complete_qc_task":
                return dict(inbound_id=self.asn, goto_judge=True)
        if area == "judge":
            if action == "scan_sheet_id":
                return self.listing(
                    [
                        dict(
                            inbound_id=self.asn,
                            seller_region="VN",
                            is_sbs=True,
                            is_cb=False,
                            total_price="100",
                            return_status=0,
                        )
                    ]
                )
            if action == "get_working_list":
                return self.listing(self.plan())
            if action == "search_sku_checked_list":
                item = next(i for i in self.plan() if i["qc_item_no"] == p["qc_item_no"])
                return self.listing(
                    [
                        dict(
                            item,
                            is_disputed=False,
                            is_skip_judge_result=True,
                            judge_result=1,
                            is_shop_disable_rts=0,
                            item_price="50",
                            return_reason=6,
                            channel_integrated_type=0,
                            parcel_threshold_value="",
                            need_3pl_claim=0,
                        )
                    ]
                )
            if action == "get_suggest_follow_up":
                return dict(
                    suggest_follow_up=8 if b["sku_quality"] else 4,
                    disable_modify_follow_up=False,
                    disable_follow_up_action_list=[],
                )
            if action == "next_item_judge":
                self.judged.append(b)
                return self.listing([])
            if action == "check_is_all_judged":
                return dict(is_all_judged=len(self.judged) == len(self.saved), is_to_dispute=False)
            if action == "confirm_judge":
                return dict(is_loading=False)
        if area == "receiving":
            if action == "get_working_list":
                totals = {}
                for item in self.received:
                    if item["device_id"] == p["device_id"]:
                        key = (item["inbound_id"], item["sku_id"])
                        totals[key] = totals.get(key, 0) + item["qty"]
                return self.listing(
                    [
                        dict(inbound_id=asn, sku_id=sku, receive_qty=qty)
                        for (asn, sku), qty in totals.items()
                    ]
                )
            if action == "scan_device_id":
                return dict(device_id=b["device_id"])
            if action == "select_receiving_asn":
                return {}
            if action == "get_to_receive_item_list":
                return self.listing(
                    [
                        dict(
                            item_no=i["qc_item_no"],
                            sku_quality=i["sku_quality"],
                            damage_type=i["damage_type"],
                            damage_degree=i["damage_degree"],
                            receivable_qty=s["batch_qty"],
                        )
                        for i, s in zip(self.plan(), self.saved)
                        if i["qc_item_no"] not in [r["item_no"] for r in self.received]
                    ]
                )
            if action == "save_received_item":
                self.received.append(b)
                return dict(
                    is_item_all_received=True,
                    is_sku_all_received=len(self.received) == len(self.saved),
                    is_asn_all_received=len(self.received) == len(self.saved),
                )
        raise AssertionError((area, action))


class QcTests(unittest.TestCase):
    def test_alias_fallback_reuses_task_in_both_warehouses_and_caches_result(self):
        codes = (
            "6977396930331",
            "8850029042237",
            "VNH0060173-0",
            "LA-DGPB-71139-CHESTNUTBROWN-1PCS",
        )
        for site in ("VNDL", "VNDB"):
            self.api = FakeWms(site)
            for index, code in enumerate(codes):
                with self.subTest(site=site, code=code):
                    self.command("qc xem good " + site + " SPXVN1")
                    before = self.command("qc danh sách")["data"]["qc_draft"]["orders"]["SPXVN1"]
                    first = (
                        {"retcode": 3040000, "data": {}}
                        if index % 2
                        else {"retcode": 0, "data": {"list": [], "total": 0}}
                    )
                    second = {
                        "retcode": 0,
                        "data": {
                            "sku_id": "12_34",
                            "is_abnormal": "0",
                            "task_id": self.api.task,
                            "inbound_id": self.api.asn,
                        },
                    }
                    with patch.object(
                        self.api, "ri_qc_request", side_effect=[first, second]
                    ) as api:
                        data = self.command("qc mã SPXVN1 " + code)["data"]
                        self.assertEqual(data["qc_resolution"]["status"], "matched")
                        self.assertEqual(data["qc_resolution"]["sku"], "12_34")
                        self.assertEqual(
                            [c.args for c in api.call_args_list],
                            [("riqc", "scan_sku_id"), ("riqc", "get_qc_sku_info")],
                        )
                        for request in api.call_args_list:
                            self.assertEqual(
                                request.kwargs,
                                {
                                    "params": {"task_id": self.api.task, "sku_id": code},
                                    "body": None,
                                },
                            )
                        self.command("qc mã SPXVN1 " + code)
                        self.assertEqual(api.call_count, 2)
                        self.assertEqual(
                            data["qc_draft"]["orders"]["SPXVN1"]["entries"], before["entries"]
                        )
                        self.assertNotIn("scan_state", data["qc_draft"])
                    self.assertEqual(self.api.saved + self.api.judged + self.api.received, [])
                    self.command("qc xóa")

    def test_fallback_failure_never_caches_or_confirms_alias(self):
        self.command("qc xem good VNDL SPXVN1")
        for failure in (
            TimeoutError(),
            {"retcode": -224011, "data": {}},
            {"retcode": 403, "data": {}},
            {"retcode": 0, "data": {"sku_id": "12_34", "task_id": "QCVNDB1"}},
            {"retcode": 0, "data": {"sku_info": {"sku_id": "12_34"}, "asn": "OTHER"}},
            {"retcode": 0, "data": {"sku_id": "12_34", "is_using_unit": True}},
            {"retcode": 0, "data": {"sku_id": "12_34", "is_using_unit": "true"}},
            {"retcode": 0, "data": {"sku_id": "12_34", "is_abnormal": 0.0}},
            {"retcode": 0, "data": {"sku_id": "12_34", "sku": "99_99"}},
            {"retcode": 0, "data": {"list": None}},
        ):
            with (
                self.subTest(failure=failure),
                patch.object(
                    self.api,
                    "ri_qc_request",
                    side_effect=[
                        {"retcode": 0, "data": {"list": []}},
                        failure,
                    ],
                ) as api,
            ):
                with self.assertRaises(CommandError):
                    self.command("qc mã SPXVN1 6977396930331")
                self.assertEqual(api.call_count, 2)
            order = self.command("qc danh sách")["data"]["qc_draft"]["orders"]["SPXVN1"]
            self.assertEqual(order["skus"]["12_34"]["barcodes"], [])

    def test_fallback_accepts_nested_identity_and_deduplicates_same_sku(self):
        self.command("qc xem good VNDL SPXVN1")
        for index, data in enumerate(
            (
                {"sku_info": {"sku": "12_34", "is_abnormal": False}},
                {"list": [{"sku_id": "12_34"}, {"sku_id": "12_34"}], "total": 2},
            )
        ):
            with (
                self.subTest(data=data),
                patch.object(
                    self.api,
                    "ri_qc_request",
                    side_effect=[
                        {"retcode": 0, "data": {}},
                        {"retcode": 0, "data": data},
                    ],
                ),
            ):
                self.assertEqual(
                    self.command("qc mã SPXVN1 ALIAS-" + str(index))["data"]["qc_resolution"][
                        "status"
                    ],
                    "matched",
                )

    def test_unknown_alias_resolves_in_current_task_and_is_cached(self):
        for site in ("VNDL", "VNDB"):
            with self.subTest(site=site):
                self.command("qc xóa") if site == "VNDB" else None
                self.api = FakeWms(site)
                self.command("qc xem good " + site + " SPXVN1")
                original = self.api.ri_qc_request

                def resolve(area, action, **kwargs):
                    if action == "scan_sku_id":
                        self.assertEqual(
                            kwargs,
                            {
                                "params": {"task_id": "QC" + site + "1", "sku_id": "6977396930331"},
                                "body": None,
                            },
                        )
                        return {
                            "retcode": 0,
                            "data": {"list": [{"sku_id": "12_34", "is_abnormal": 0}]},
                        }
                    return original(area, action, **kwargs)

                with patch.object(self.api, "ri_qc_request", side_effect=resolve) as api:
                    result = self.command("qc mã SPXVN1 6977396930331")["data"]
                    self.assertEqual(result["qc_resolution"]["sku"], "12_34")
                    self.assertIn(
                        "6977396930331",
                        result["qc_draft"]["orders"]["SPXVN1"]["skus"]["12_34"]["barcodes"],
                    )
                    self.command("qc mã SPXVN1 6977396930331")
                    self.assertEqual(api.call_count, 1)
                self.assertEqual(self.api.saved + self.api.judged + self.api.received, [])

    def test_alias_response_must_belong_to_selected_order(self):
        self.command("qc xem good VNDL SPXVN1")
        for item in ({"sku_id": "99_99"}, {"sku_id": "12_34", "is_abnormal": 1}):
            with (
                self.subTest(item=item),
                patch.object(
                    self.api, "ri_qc_request", return_value={"retcode": 0, "data": {"list": [item]}}
                ) as api,
            ):
                result = self.command("qc mã SPXVN1 VNH0060173-0")["data"]
                self.assertEqual(result["qc_resolution"]["status"], "unmatched")
                self.assertEqual(api.call_count, 1)
                self.assertEqual(
                    result["qc_draft"]["orders"]["SPXVN1"]["skus"]["12_34"]["barcodes"], []
                )
        for data in (
            {"list": [{"sku_id": "12_34", "task_id": "QCVNDL999"}]},
            {"list": [{"sku_id": "12_34"}], "total": 2},
            {"list": [None]},
        ):
            with (
                self.subTest(data=data),
                patch.object(self.api, "ri_qc_request", return_value={"retcode": 0, "data": data}),
            ):
                with self.assertRaises(CommandError):
                    self.command("qc mã SPXVN1 VNH0060173-0")

    def test_alias_errors_do_not_become_success_or_inspection(self):
        self.command("qc xem good VNDL SPXVN1")
        for retcode in (-224011, 403, 500):
            with (
                self.subTest(retcode=retcode),
                patch.object(
                    self.api, "ri_qc_request", return_value={"retcode": retcode, "data": {}}
                ),
            ):
                with self.assertRaises(ri_qc.WmsRejected):
                    self.command("qc mã SPXVN1 8850029042237")
        with patch.object(self.api, "ri_qc_request", side_effect=TimeoutError):
            with self.assertRaises(ri_qc.WmsReadInterrupted):
                self.command("qc mã SPXVN1 8850029042237")
        with patch.object(self.api, "ri_qc_request", side_effect=[
            {"retcode": 3040000, "data": {}},
            {"retcode": 3040000, "data": {}},
            {"retcode": 0, "data": {"list": [], "total": 0}},
        ]):
            self.assertEqual(
                self.command("qc mã SPXVN1 8850029042237")["data"]["qc_resolution"]["status"],
                "unmatched",
            )
        self.assertEqual(self.api.saved + self.api.judged + self.api.received, [])

    def test_ambiguous_alias_does_not_cache_first_sku(self):
        self.command("qc xem good VNDL SPXVN1")
        with closing(sqlite3.connect(self.db)) as cx, cx:
            draft = json.loads(cx.execute("SELECT data FROM ri_qc_drafts").fetchone()[0])
            draft["orders"]["SPXVN1"]["skus"]["99_99"] = copy.deepcopy(
                draft["orders"]["SPXVN1"]["skus"]["12_34"]
            )
            cx.execute("UPDATE ri_qc_drafts SET data=?", (json.dumps(draft),))
        with patch.object(
            self.api,
            "ri_qc_request",
            return_value={
                "retcode": 0,
                "data": {"list": [{"sku_id": "12_34"}, {"sku_id": "99_99"}]},
            },
        ) as api:
            result = self.command("qc mã SPXVN1 VNH0060173-0")["data"]
            self.assertEqual(result["qc_resolution"]["status"], "ambiguous")
            self.assertEqual(api.call_count, 1)
            self.assertTrue(
                all(
                    not info["barcodes"]
                    for info in result["qc_draft"]["orders"]["SPXVN1"]["skus"].values()
                )
            )

    def test_changed_basket_only_receives_remaining_items(self):
        self.prepare()
        original = self.api.ri_qc_request

        def stop_after_good(area, action, **kwargs):
            result = original(area, action, **kwargs)
            if action == "save_received_item" and kwargs["body"]["device_id"] == "RIBOLD":
                ri_qc._RUNS[("owner", "desktop")].set()
            return result

        with patch.object(self.api, "ri_qc_request", side_effect=stop_after_good):
            self.command("qc chạy RIBOLD RIBDAMEOLD")
        self.assertEqual(len(self.api.received), 1)
        self.command("qc chạy RIBNEW RIBDAMENEW")
        self.assertEqual([r["device_id"] for r in self.api.received], ["RIBOLD", "RIBDAMENEW"])
        self.assertEqual(sum(r["qty"] for r in self.api.received), 2)
        self.assertEqual(len(self.api.saved), 2)

    def test_atomic_sku_save_and_invalid_edit_preserves_previous(self):
        self.command("qc xem good VNDL SPXVN1")
        self.command("qc lưu SPXVN1 12_34 1 1 wh 100 | RÁCH VỎ | WH ĐÓNG SAI SOP")
        before = self.command("qc danh sách")["data"]["qc_draft"]
        entries = before["orders"]["SPXVN1"]["entries"]
        self.assertEqual([(e["kind"], e["qty"]) for e in entries], [("good", 1), ("wh", 1)])
        self.assertEqual(entries[1]["qc_note"], "RÁCH VỎ")
        for text in (
            "qc lưu SPXVN1 12_34 2 1 wh 100 | A | B",
            "qc lưu SPXVN1 12_34 1 1 wh 100 | - | -",
        ):
            with self.assertRaises(CommandError):
                self.command(text)
            self.assertEqual(self.command("qc danh sách")["data"]["qc_draft"], before)
        self.command("qc chạy RIB1 RIB2")
        with self.assertRaises(CommandError):
            self.command("qc lưu SPXVN1 12_34 2 0 wh 100 | - | -")

    def test_progress_is_throttled_without_history_growth(self):
        self.prepare()
        with closing(sqlite3.connect(self.db)) as cx:
            raw = cx.execute("SELECT data FROM ri_qc_drafts").fetchone()[0]
            import json

            flow = ri_qc.Flow(cx, "owner", "desktop", json.loads(raw), raw)
            flow.active_order = flow.draft["orders"]["SPXVN1"]
            history = cx.execute("SELECT count(*) FROM ri_qc_history").fetchone()[0]
            with patch.object(ri_qc.time, "monotonic", return_value=100):
                for i in range(50):
                    flow.progress(str(i))
            persisted = json.loads(cx.execute("SELECT data FROM ri_qc_drafts").fetchone()[0])
            self.assertEqual(persisted["revision"], json.loads(raw)["revision"] + 1)
            self.assertEqual(
                cx.execute("SELECT count(*) FROM ri_qc_history").fetchone()[0], history
            )
            flow.save()
            persisted = json.loads(cx.execute("SELECT data FROM ri_qc_drafts").fetchone()[0])
            self.assertEqual(persisted["orders"]["SPXVN1"]["progress"], "Đang 49")

    def seed_sync_receipt(self, response='{}', suffix='/qc/12_34/good'):
        self.prepare()
        sent = dict(sku_id='12_34', sku_quality=0, batch_qty=2)
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute('INSERT INTO ri_qc_receipts VALUES(?,?,?,?)',
                       ('VNDL', self.api.task + suffix, json.dumps(sent), response))
        return sent

    def test_preview_preserves_writes_without_removed_qc_sync(self):
        for index, (response, suffix) in enumerate([
            ('{}', '/qc/12_34/good'), (None, '/qc/12_34/good'),
            ('{}', '/complete'),
        ]):
            with self.subTest(response=response, suffix=suffix):
                self.db = str(Path(self.tmp.name) / f'no-sync-{index}.db')
                self.api = FakeWms()
                self.seed_sync_receipt(response=response, suffix=suffix)
                with closing(sqlite3.connect(self.db)) as cx:
                    before = cx.execute('SELECT * FROM ri_qc_receipts').fetchall()
                self.api.calls.clear()
                self.command('qc xem VNDL SPXVN1')
                self.assertEqual(self.api.calls, [])
                with closing(sqlite3.connect(self.db)) as cx:
                    self.assertEqual(cx.execute('SELECT * FROM ri_qc_receipts').fetchall(), before)
                with self.assertRaises(CommandError):
                    self.command('qc lưu SPXVN1 12_34 2 0 wh 100 | - | -')

    def legacy_date_failure(self):
        self.prepare()
        original_write = ri_qc.Flow.write
        original_request = self.api.ri_qc_request

        def dated_write(flow, api, area, action, key, body):
            if action == "save_qc_batch":
                body = dict(
                    body, production_date=1788998400, expiration_date=1812585600, lifecycle=365
                )
            return original_write(flow, api, area, action, key, body)

        def reject_dame(area, action, **kwargs):
            if action == "save_qc_batch" and kwargs["body"]["sku_quality"] == 1:
                return dict(retcode=-200001, data=None)
            return original_request(area, action, **kwargs)

        with (
            patch.object(ri_qc.Flow, "write", dated_write),
            patch.object(self.api, "ri_qc_request", reject_dame),
        ):
            with self.assertRaises(CommandError):
                self.command("qc chạy RIB1 RIB2")
        self.assertEqual(len(self.api.saved), 1)

    def test_legacy_date_rejection_resumes_only_after_quantity_check(self):
        self.legacy_date_failure()
        self.mark_legacy_date_error()
        result = self.command("qc chạy RIB1 RIB2")
        self.assertTrue(result["ok"])
        self.assertEqual(len(self.api.saved), 2)
        self.assertEqual(self.api.saved[0]["lifecycle"], 365)
        self.assertEqual(self.api.saved[1]["lifecycle"], 1095)
        self.assertGreater(self.api.saved[1]["production_date"], 0)
        self.assertEqual(self.api.saved[1]["expiration_date"] - self.api.saved[1]["production_date"],
                         1095 * 86400)
        self.assertEqual(self.api.saved[0]["production_date"], 1788998400)
        self.assertEqual(len(self.api.received), 2)

    def mark_legacy_date_error(self):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            draft = json.loads(cx.execute('SELECT data FROM ri_qc_drafts').fetchone()[0])
            order = draft['orders']['SPXVN1']
            order['qc_date_failures'] = {self.api.task + '/qc/12_34/wh': True}
            cx.execute('UPDATE ri_qc_drafts SET data=?', (json.dumps(draft),))

    def test_rejected_455_days_resumes_with_450_without_repeating_good(self):
        self.api.lifecycle = 450
        self.api.dates = dict(production_date=1791676800, expiration_date=1830556800)
        self.prepare()
        original_write = ri_qc.Flow.write
        original_request = self.api.ri_qc_request

        def old_write(flow, api, area, action, key, body):
            if action == 'save_qc_batch' and body['sku_quality'] == 1:
                body = dict(body, lifecycle=455)
            return original_write(flow, api, area, action, key, body)

        def validate(area, action, **kwargs):
            if action == 'save_qc_batch' and kwargs['body']['lifecycle'] != 450:
                return dict(retcode=-200001, data=None,
                            message='GRPC ERROR: Lifecycle is not equal to Expiration Date - Production Date')
            return original_request(area, action, **kwargs)

        with patch.object(self.api, 'ri_qc_request', validate):
            with patch.object(ri_qc.Flow, 'write', old_write):
                with self.assertRaises(CommandError):
                    self.command('qc chạy RIB1 RIB2')
            self.assertEqual(len(self.api.saved), 1)
            self.assertTrue(self.command('qc chạy RIB1 RIB2')['ok'])
        self.assertEqual(len(self.api.saved), 2)
        for payload in self.api.saved:
            self.assertEqual(payload['production_date'], 1791676800)
            self.assertEqual(payload['expiration_date'], 1830556800)
            self.assertEqual(payload['lifecycle'], 450)

    def test_corrected_date_rejection_is_not_replayed_unchanged(self):
        self.api.dates = dict(production_date=1791676800, expiration_date=1830556800)
        self.prepare()
        original_request = self.api.ri_qc_request
        attempts = []

        def reject(area, action, **kwargs):
            if action == 'save_qc_batch':
                attempts.append(kwargs['body'])
                return dict(retcode=-200001, data=None)
            return original_request(area, action, **kwargs)

        with patch.object(self.api, 'ri_qc_request', reject):
            for _ in range(2):
                with self.assertRaises(CommandError):
                    self.command('qc chạy RIB1 RIB2')
        self.assertEqual(len(attempts), 1)

    def test_legacy_rejection_does_not_replay_after_external_qc(self):
        self.legacy_date_failure()
        # Another tool has changed the task since the rejection.
        self.api.saved.append(
            dict(self.api.saved[0], sku_quality=1, damage_type=5, damage_degree=10)
        )
        before = len(self.api.calls)
        with self.assertRaises(CommandError):
            self.command("qc chạy RIB1 RIB2")
        self.assertFalse(any(action == "save_qc_batch" for _, action, _ in self.api.calls[before:]))

    def test_repeated_rejection_without_dates_is_not_retried(self):
        self.legacy_date_failure()
        original = self.api.ri_qc_request

        def reject(area, action, **kwargs):
            if action == "save_qc_batch":
                self.api.calls.append((area, action, kwargs["body"]))
                return dict(retcode=-200001, data=None)
            return original(area, action, **kwargs)

        with patch.object(self.api, "ri_qc_request", reject):
            with self.assertRaises(CommandError):
                self.command("qc chạy RIB1 RIB2")
            count = len(self.api.calls)
            with self.assertRaises(CommandError):
                self.command("qc chạy RIB1 RIB2")
            self.assertEqual(len(self.api.calls), count)

    def test_preview_default_good_is_local_and_accepts_more_than_twenty_orders(self):
        for index in range(25):
            self.api.asn = "RIVNDL" + str(index)
            self.api.task = "QCVNDL" + str(index)
            result = self.command("qc xem good VNDL SPXVN" + str(index))
        orders = result["data"]["qc_draft"]["orders"]
        self.assertEqual(len(orders), 25)
        self.assertTrue(
            all(
                o["entries"]
                == [dict(sku="12_34", qty=2, kind="good", quality=0, qc_note="", judge_note="")]
                for o in orders.values()
            )
        )
        self.assertEqual(self.api.saved, [])
        self.assertEqual(self.api.judged, [])
        self.assertEqual(self.api.received, [])

    def test_two_judge_items_same_mapped_sku_are_not_overwritten(self):
        self.command("qc xem VNDL SPXVN1")
        self.command("qc good SPXVN1 12_34 2")
        original = self.api.plan

        def split_plan():
            first = original()[0]
            first.update(sku_id="99_99", actual_sku_id_and_qty_list=["12_34(1)"])
            second = dict(first, qc_item_no="JS1")
            return [first, second]

        self.api.plan = split_plan
        original_handle = self.api.handle

        def handle(area, action, p, b):
            result = original_handle(area, action, p, b)
            if area == "judge" and action == "check_is_all_judged":
                result["is_all_judged"] = len(self.api.judged) == 2
            return result

        self.api.handle = handle
        self.command("qc chạy RIBGOOD -")
        self.assertEqual([r["qc_item_no"] for r in self.api.judged], ["JS0", "JS1"])
        self.assertEqual(sum(r["qty"] for r in self.api.received), 2)

    def test_combo_multiple_skus_preserves_quality_and_resume_after_receiving(self):
        original = self.api.handle

        def handle(area, action, p, b):
            if area == "riqc" and action == "get_qc_work_list":
                return self.api.listing(
                    [
                        dict(
                            sku_id=sku,
                            sku_name=sku,
                            qc_qty=sum(
                                s["batch_qty"] for s in self.api.saved if s["sku_id"] == sku
                            ),
                            good_qty=sum(
                                s["batch_qty"]
                                for s in self.api.saved
                                if s["sku_id"] == sku and s["sku_quality"] == 0
                            ),
                            damage_qty=sum(
                                s["batch_qty"]
                                for s in self.api.saved
                                if s["sku_id"] == sku and s["sku_quality"] == 1
                            ),
                        )
                        for sku in ("12_34", "56_78")
                    ]
                )
            result = original(area, action, p, b)
            if action == "get_qc_sku_info":
                result.update(sku_id=p["sku_id"], receivable_qty=1)
            if area == "judge" and action in ("get_working_list", "search_sku_checked_list"):
                item = result["list"][-1]
                item.update(
                    sku_id="99_99",
                    qc_item_no="JS0",
                    sku_quality=1,
                    damage_type=5,
                    damage_degree=10,
                    actual_sku_id_and_qty_list=["12_34(1)", "56_78(1)"],
                )
                return self.api.listing([item])
            if area == "judge" and action == "check_is_all_judged":
                result["is_all_judged"] = len(self.api.judged) == 1
            if action == "get_to_receive_item_list":
                allowed = {
                    "JS" + str(i)
                    for i, s in enumerate(self.api.saved)
                    if s["sku_id"] == p["sku_id"]
                }
                return self.api.listing([r for r in result["list"] if r["item_no"] in allowed])
            return result

        self.api.handle = handle
        self.command("qc xem VNDL SPXVN1")
        self.command("qc good SPXVN1 12_34 1")
        self.command("qc dame SPXVN1 56_78 1 wh 100 | RÁCH | WH")
        request = self.api.ri_qc_request

        def stop_after_first_receive(area, action, **kwargs):
            result = request(area, action, **kwargs)
            if action == "save_received_item" and len(self.api.received) == 1:
                self.command("qc dừng")
            return result

        self.api.ri_qc_request = stop_after_first_receive
        result = self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(result["data"]["qc_draft"]["state"], "paused")
        self.api.ri_qc_request = request
        self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(len(self.api.saved), 2)
        self.assertEqual(len(self.api.judged), 1)
        self.assertEqual(
            [(r["sku_id"], r["device_id"]) for r in self.api.received],
            [("12_34", "RIBGOOD"), ("56_78", "RIBDAME")],
        )

    def test_combo_dame_judged_once_and_components_received_separately(self):
        for cause, damage, claim in [("wh", 5, 0), ("3pl", 6, 3)]:
            with self.subTest(cause=cause):
                self.db = str(Path(self.tmp.name) / (cause + ".db"))
                self.api = FakeWms()
                self.prepare(cause)
                original = self.api.handle

                def combo_handle(area, action, p, b):
                    data = original(area, action, p, b)
                    if area == "judge" and action in (
                        "get_working_list",
                        "search_sku_checked_list",
                    ):
                        item = data["list"][-1]
                        item.update(
                            sku_id="99_99",
                            qc_item_no="JS0",
                            sku_mapping_type=1,
                            actual_sku_id_and_qty_list=["12_34(2)"],
                            sku_quality=1,
                            damage_type=damage,
                            damage_degree=10,
                        )
                        data = self.api.listing([item])
                    if area == "judge" and action == "check_is_all_judged":
                        data["is_all_judged"] = len(self.api.judged) == 1
                    return data

                self.api.handle = combo_handle
                result = self.command("qc chạy RIBGOOD RIBDAME")
                self.assertTrue(result["data"]["qc_draft"]["orders"]["SPXVN1"]["done"])
                self.assertEqual(len(self.api.judged), 1)
                judged = self.api.judged[0]
                self.assertEqual(
                    (judged["sku_id"], judged["suggest_follow_up"], judged["follow_up"]),
                    ("99_99", 8, 4),
                )
                self.assertEqual(judged["need_3pl_claim"], claim)
                self.assertEqual(judged["follow_up_remark"], "WH ĐÓNG SAI SOP")
                self.assertEqual(
                    [r["device_id"] for r in self.api.received], ["RIBGOOD", "RIBDAME"]
                )
                self.command("qc chạy RIBGOOD RIBDAME")
                self.assertEqual(len(self.api.saved), 2)
                self.assertEqual(len(self.api.judged), 1)
                self.assertEqual(len(self.api.received), 2)

    def test_judge_mismatch_identifies_item_and_does_not_write_judging(self):
        self.prepare()
        original = self.api.plan

        def mismatched():
            items = original()
            items[0]["damage_type"] = 6
            return items

        self.api.plan = mismatched
        with self.assertRaisesRegex(CommandError, "Judging lệch SKU 12_34, item JS0"):
            self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(self.api.judged, [])
        self.assertEqual(self.api.received, [])

    def test_stop_during_qc_keeps_receipt_and_resumes_remaining_steps(self):
        self.prepare()
        original = self.api.ri_qc_request
        snapshots = []

        def stop_after_write(area, action, **kwargs):
            result = original(area, action, **kwargs)
            if action == "save_qc_batch" and not snapshots:
                snapshots.append(self.command("qc danh sách")["data"]["qc_draft"])
                self.command("qc dừng")
            return result

        self.api.ri_qc_request = stop_after_write
        result = self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(result["data"]["qc_draft"]["state"], "paused")
        self.assertIn("Đang QC", snapshots[0]["orders"]["SPXVN1"]["progress"])
        self.assertEqual(len(self.api.saved), 1)
        self.assertEqual(self.api.received, [])
        self.api.ri_qc_request = original
        result = self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(len(self.api.saved), 2)
        self.assertEqual(len(self.api.received), 2)
        self.assertTrue(result["data"]["qc_draft"]["orders"]["SPXVN1"]["done"])
        self.assertEqual(result["data"]["qc_draft"]["orders"]["SPXVN1"]["progress"], "Đã Receiving")

    def test_single_quality_only_requires_its_receiving_basket(self):
        self.command("qc xem VNDL SPXVN1")
        self.command("qc good SPXVN1 12_34 2")
        self.command("qc chạy RIB1 -")
        self.assertEqual(self.api.received[0]["device_id"], "RIB1")

    def test_missing_required_basket_does_not_write_wms(self):
        self.command("qc xem VNDL SPXVN1")
        self.command("qc good SPXVN1 12_34 2")
        with self.assertRaises(CommandError):
            self.command("qc chạy - RIB2")
        self.assertEqual(self.api.saved, [])

    def test_preview_keeps_sku_images_for_display(self):
        original = self.api.handle
        url = "https://mms.img.susercontent.com/example"

        def handle(area, action, params, body):
            data = original(area, action, params, body)
            if action == "get_qc_sku_info":
                data["sku_images"] = [url, url, None, "javascript:bad"]
            return data

        with patch.object(self.api, "handle", side_effect=handle):
            result = self.command("qc xem VNDL SPXVN1")
        self.assertEqual(
            result["data"]["qc_draft"]["orders"]["SPXVN1"]["skus"]["12_34"]["images"], [url]
        )

    def test_asn_scan_uses_search_asn_directly(self):
        result = self.command("qc xem VNDL RIVNDL1")
        order = result["data"]["qc_draft"]["orders"]["RIVNDL1"]
        self.assertEqual(order["asn"], "RIVNDL1")
        self.assertIn("12_34", order["skus"])
        self.assertFalse(any(action == "scan_sheet_id" for _, action, _ in self.api.calls))
        self.assertTrue(
            any(
                action == "search_asn" and payload == {"asn": "RIVNDL1"}
                for _, action, payload in self.api.calls
            )
        )

    def test_asn_from_another_warehouse_is_rejected(self):
        with self.assertRaisesRegex(CommandError, "đơn thuộc VNDB; đang chọn VNDL"):
            self.command("qc xem VNDL RIVNDB1")
        self.assertEqual(self.api.calls, [])

    def test_asn_and_tracking_number_cannot_duplicate_same_task(self):
        self.command("qc xem VNDL RIVNDL1")
        with self.assertRaises(CommandError):
            self.command("qc xem VNDL SPXVN1")
        orders = self.command("qc danh sách")["data"]["qc_draft"]["orders"]
        self.assertEqual(list(orders), ["RIVNDL1"])

    def test_incomplete_order_allows_next_scan_to_reach_wms(self):
        self.command("qc xem VNDL SPXVN1")
        self.command("qc good SPXVN1 12_34 1")
        count = len(self.api.calls)
        with self.assertRaises(CommandError):
            self.command("qc xem VNDL SPXVN2")
        self.assertGreater(len(self.api.calls), count)

    def test_batch_continues_after_one_order_fails(self):
        with closing(sqlite3.connect(":memory:")) as cx:
            ri_qc.initialize(cx)
            draft = dict(id="test", site="VNDL", state="draft", orders={"SPX1": {}, "SPX2": {}})
            flow = ri_qc.Flow(cx, "test", "desktop", draft)
            visited = []

            def run_order(api, baskets, awb, order, stage=None):
                visited.append((awb, stage))
                if awb == "SPX1":
                    ri_qc.fail("Lỗi đơn đầu")

            with patch.object(flow, "run_order", side_effect=run_order):
                with self.assertRaisesRegex(CommandError, "Lỗi đơn đầu"):
                    flow.run(None, ["RIB1", "RIB2"])
            self.assertEqual(
                visited, [("SPX1", "qc"), ("SPX2", "qc"), ("SPX2", "judge"), ("SPX2", "receiving")]
            )
            self.assertTrue(draft["orders"]["SPX2"]["done"])
            self.assertEqual(draft["orders"]["SPX1"]["error"], "Lỗi đơn đầu")

    def test_scanning_and_editing_next_batch_while_current_batch_runs(self):
        self.prepare()
        pending_api = FakeWms()
        pending_api.task, pending_api.asn = "QCVNDL2", "RIVNDL2"
        self.api.qc_preview_session = lambda: nullcontext(pending_api)
        entered, release = threading.Event(), threading.Event()
        original = self.api.handle

        def hold_write(area, action, p, b):
            if action == "save_qc_batch" and not entered.is_set():
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("test did not release QC")
            return original(area, action, p, b)

        self.api.handle = hold_write
        with ThreadPoolExecutor(max_workers=1) as pool:
            run = pool.submit(self.command, "qc chạy RIBGOOD RIBDAME")
            try:
                self.assertTrue(entered.wait(5))
                added = self.command("qc xem good VNDL SPXVN2")["data"]["qc_draft"]
                self.assertEqual(set(added["orders"]), {"SPXVN1", "SPXVN2"})
                self.command("qc bỏ SPXVN2 12_34 good")
                self.command("qc dame SPXVN2 12_34 2 wh 100 | RÁCH | WH")
                for text in (
                    "qc good SPXVN1 12_34 1",
                    "qc bỏ SPXVN1",
                    "qc xóa",
                    "qc chạy RIBGOOD RIBDAME",
                ):
                    with self.assertRaises(CommandError):
                        self.command(text)
            finally:
                release.set()
            result = run.result(timeout=5)["data"]["qc_draft"]
        self.assertTrue(result["orders"]["SPXVN1"]["done"])
        self.assertFalse(result["orders"]["SPXVN2"].get("done", False))
        self.assertEqual(result["orders"]["SPXVN2"]["entries"][0]["kind"], "wh")
        self.assertNotIn("running_orders", result)
        self.assertEqual(result["state"], "draft")
        self.assertEqual(pending_api.saved, [])
        self.assertEqual(pending_api.received, [])
        self.command("qc bỏ SPXVN1")
        self.api = pending_api
        self.assertTrue(self.command("qc chạy - RIBDAME")["ok"])
        self.assertEqual(len(pending_api.received), 1)
        self.assertEqual(pending_api.received[0]["device_id"], "RIBDAME")

    def test_receiving_errors_are_retried_after_waiting_orders(self):
        with closing(sqlite3.connect(":memory:")) as cx:
            ri_qc.initialize(cx)
            draft = dict(id="queue", site="VNDL", state="draft", orders={"A": {}, "B": {}})
            flow = ri_qc.Flow(cx, "queue", "desktop", draft)
            visited = []

            def run_order(api, baskets, awb, order, stage=None):
                visited.append((awb, stage))
                if awb == "A" and stage == "receiving" and visited.count(("A", "receiving")) == 1:
                    raise ri_qc.WmsListChanged()

            with patch.object(flow, "run_order", side_effect=run_order):
                flow.run(None, ["RIB1", "RIB2"])
            self.assertEqual(
                visited,
                [
                    ("A", "qc"),
                    ("B", "qc"),
                    ("A", "judge"),
                    ("B", "judge"),
                    ("A", "receiving"),
                    ("B", "receiving"),
                    ("A", "receiving"),
                ],
            )
            self.assertTrue(all(o["done"] and "error" not in o for o in draft["orders"].values()))

    def test_multiple_orders_complete_each_stage_before_next_stage(self):
        first, second = FakeWms(), FakeWms()
        second.task, second.asn = "QCVNDL2", "RIVNDL2"
        active = [first]
        calls = []

        def request(area, action, params=None, body=None):
            data = body or params or {}
            identity = data.get("task_id") or data.get("inbound_id") or data.get("sheet_id")
            if identity:
                active[0] = second if identity in ("SPXVN2", second.task, second.asn) else first
            calls.append((area, action, active[0].asn))
            if area == "receiving" and action == "get_working_list":
                items = []
                for api in (first, second):
                    items.extend(api.handle(area, action, params or {}, body or {})["list"])
                return dict(retcode=0, data=dict(total=len(items), list=items))
            return active[0].ri_qc_request(area, action, params=params, body=body)

        with patch.object(self.api, "ri_qc_request", side_effect=request):
            self.command("qc xem good VNDL SPXVN1 SPXVN2")
            result = self.command("qc chạy RIBGOOD -")
        writes = [
            (area, asn)
            for area, action, asn in calls
            if action in ("complete_qc_task", "confirm_judge", "save_received_item")
        ]
        self.assertEqual(
            writes,
            [
                ("riqc", first.asn),
                ("riqc", second.asn),
                ("judge", first.asn),
                ("judge", second.asn),
                ("receiving", first.asn),
                ("receiving", second.asn),
            ],
        )
        self.assertTrue(all(o["done"] for o in result["data"]["qc_draft"]["orders"].values()))
        self.assertEqual([len(first.received), len(second.received)], [1, 1])

    def test_resume_after_judging_failure_skips_completed_qc_stage(self):
        self.prepare()
        original = self.api.handle

        def reject_judging(area, action, p, b):
            if action == "get_working_list" and area == "judge":
                raise TimeoutError("offline")
            return original(area, action, p, b)

        self.api.handle = reject_judging
        with self.assertRaises(CommandError):
            self.command("qc chạy RIBGOOD RIBDAME")
        draft = self.command("qc danh sách")["data"]["qc_draft"]
        self.assertEqual(draft["orders"]["SPXVN1"]["completed_stages"], ["qc"])
        self.api.handle = original
        self.api.calls.clear()
        self.assertTrue(self.command("qc chạy RIBGOOD RIBDAME")["ok"])
        self.assertFalse(any(area == "riqc" for area, _, _ in self.api.calls))
        self.assertEqual(len(self.api.saved), 2)

    def test_delete_edit_and_remove_order(self):
        self.prepare()
        self.command("qc bỏ SPXVN1 12_34 wh")
        self.command("qc good SPXVN1 12_34 2")
        result = self.command("qc danh sách")["data"]["qc_draft"]
        self.assertEqual(result["orders"]["SPXVN1"]["entries"][0]["qty"], 2)
        self.command("qc bỏ SPXVN1")
        self.assertEqual(self.command("qc danh sách")["data"]["qc_draft"]["orders"], {})

    def test_can_edit_and_delete_started_order_without_replaying_wms(self):
        self.prepare()
        self.api.lose = "save_qc_batch"
        with self.assertRaises(CommandError):
            self.command("qc chạy RIB1 RIB2")
        calls = len(self.api.calls)
        self.command("qc bỏ SPXVN1 12_34 good")
        draft = self.command("qc danh sách")["data"]["qc_draft"]
        self.assertTrue(draft["orders"]["SPXVN1"]["local_edit"])
        with self.assertRaises(CommandError):
            self.command("qc chạy RIB1 RIB2")
        self.command("qc bỏ SPXVN1")
        draft = self.command("qc danh sách")["data"]["qc_draft"]
        self.assertEqual(draft["orders"], {})
        self.assertEqual(draft["state"], "draft")
        self.assertEqual(len(self.api.calls), calls)

    def test_receiving_rejection_retries_after_checking_remaining(self):
        self.prepare()
        original = self.api.ri_qc_request
        attempts = []

        def reject(area, action, **kwargs):
            if action == "save_received_item":
                attempts.append(action)
                return {"retcode": 12345, "message": "private response", "data": None}
            return original(area, action, **kwargs)

        self.api.ri_qc_request = reject
        with self.assertRaises(CommandError):
            self.command("qc chạy RIB1 RIB2")
        self.assertEqual(len(attempts), 1)  # A rejected write waits for manual Run.
        saved = len(self.api.saved)
        judged = len(self.api.judged)
        self.api.ri_qc_request = original
        self.command("qc chạy RIB1 RIB2")
        self.assertEqual(len(self.api.saved), saved)
        self.assertEqual(len(self.api.judged), judged)
        calls = len(self.api.calls)
        self.command("qc chạy RIB1 RIB2")
        self.assertEqual(len(self.api.calls), calls)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "qc.db")
        self.api = FakeWms()
        self.registry = default_registry()
        self.patches = [
            patch.object(
                ri_qc.wms_sessions, "warehouse_scope", side_effect=lambda site: nullcontext()
            ),
            patch.object(ri_qc.wms_sessions, "desktop_opener", side_effect=lambda site: self.api),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def command(self, text):
        return ri_qc.execute(self.db, "owner", self.registry.parse(text))

    def prepare(self, cause="wh"):
        self.command("qc xem VNDL SPXVN1")
        self.command("qc good SPXVN1 12_34 1")
        self.command("qc dame SPXVN1 12_34 1 " + cause + " 100 | RÁCH VỎ | WH ĐÓNG SAI SOP")

    def test_status_after_process_restart_releases_stale_running_flag(self):
        self.prepare()
        with closing(sqlite3.connect(self.db)) as cx, cx:
            draft = json.loads(cx.execute("SELECT data FROM ri_qc_drafts").fetchone()[0])
            draft.update(state="running", running_orders=["SPXVN1"])
            cx.execute("UPDATE ri_qc_drafts SET data=?", (json.dumps(draft),))
        result = self.command("qc danh sách")["data"]["qc_draft"]
        self.assertFalse(result.get("running_orders"))
        self.assertEqual(result["state"], "paused")
        self.assertEqual(result["orders"], draft["orders"])
        self.assertEqual(self.api.saved, [])

    def test_status_does_not_unlock_a_live_batch(self):
        self.prepare()
        key = ("owner", "desktop")
        with closing(sqlite3.connect(self.db)) as cx, cx:
            draft = json.loads(cx.execute("SELECT data FROM ri_qc_drafts").fetchone()[0])
            draft.update(state="running", running_orders=["SPXVN1"])
            cx.execute("UPDATE ri_qc_drafts SET data=?", (json.dumps(draft),))
        with patch.dict(ri_qc._RUNS, {key: threading.Event()}):
            result = self.command("qc danh sách")["data"]["qc_draft"]
        self.assertEqual(result["running_orders"], ["SPXVN1"])
        self.assertEqual(result["state"], "running")

    def test_mixed_order_routes_baskets_and_does_not_close(self):
        self.prepare()
        result = self.command("qc chạy RIBGOOD RIBDAME")
        self.assertTrue(result["ok"])
        self.assertEqual([r["device_id"] for r in self.api.received], ["RIBGOOD", "RIBDAME"])
        self.assertEqual(self.api.saved[1]["remark"], "RÁCH VỎ")
        self.assertEqual(self.api.judged[1]["follow_up_remark"], "WH ĐÓNG SAI SOP")
        self.assertEqual(self.api.judged[1]["need_3pl_claim"], 0)
        count = len(self.api.calls)
        self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(len(self.api.calls), count)
        self.assertFalse(any("close" in c[1] for c in self.api.calls))

    def test_3pl_uses_observed_web_default_and_mapping_uses_judge_sku(self):
        self.prepare("3pl")
        self.api.mapped = True
        self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(self.api.judged[1]["need_3pl_claim"], 3)
        self.assertEqual(self.api.judged[1]["suggest_follow_up"], 8)
        self.assertEqual(self.api.judged[1]["follow_up"], 4)
        self.assertEqual(self.api.judged[0]["sku_id"], "99_99")
        self.assertEqual(self.api.received[0]["sku_id"], "12_34")

    def test_wrong_sku_and_incomplete_quantity_never_write(self):
        self.command("qc xem VNDL SPXVN1")
        with self.assertRaises(CommandError):
            self.command("qc good SPXVN1 99_99 2")
        self.command("qc good SPXVN1 12_34 1")
        with self.assertRaises(CommandError):
            self.command("qc chạy RIBGOOD RIBDAME")
        self.assertFalse(self.api.saved)

    def test_repeated_declaration_replaces_and_checks_combined_quantity(self):
        self.prepare()
        self.command("qc good SPXVN1 12_34 1")
        with self.assertRaises(CommandError):
            self.command("qc good SPXVN1 12_34 2")
        self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(len(self.api.saved), 2)

    def test_lost_mutation_response_never_replayed_including_restart(self):
        for action in ("save_qc_batch", "complete_qc_task", "next_item_judge", "confirm_judge"):
            with self.subTest(action=action):
                self.db = str(Path(self.tmp.name) / (action + ".db"))
                self.api = FakeWms()
                self.prepare()
                self.api.lose = action
                with self.assertRaises(CommandError):
                    self.command("qc chạy RIBGOOD RIBDAME")
                writes = sum(c[1] == action for c in self.api.calls)
                with self.assertRaises(CommandError):
                    self.command("qc chạy RIBGOOD RIBDAME")
                self.assertEqual(sum(c[1] == action for c in self.api.calls), writes)
                self.command("qc xóa")
                with closing(sqlite3.connect(self.db)) as cx:
                    self.assertGreater(
                        cx.execute(
                            "SELECT count(*) FROM ri_qc_receipts WHERE response IS NULL"
                        ).fetchone()[0],
                        0,
                    )
                    self.assertGreater(
                        cx.execute("SELECT count(*) FROM ri_qc_history").fetchone()[0], 0
                    )
                self.assertEqual(sum(c[1] == action for c in self.api.calls), writes)

    def test_separate_actors_and_wrong_warehouse(self):
        self.prepare()
        token = ri_qc.request_actor.set("someone_else")
        try:
            with self.assertRaises(CommandError):
                self.command("qc chạy RIBGOOD RIBDAME")
        finally:
            ri_qc.request_actor.reset(token)
        with self.assertRaises(CommandError):
            self.command("qc xem VNDB SPXVN2")

    def test_wms_external_change_prevents_initial_write(self):
        self.prepare()
        self.api.saved.append(dict(sku_id="12_34", sku_quality=0, batch_qty=1))
        with self.assertRaises(CommandError):
            self.command("qc chạy RIBGOOD RIBDAME")
        self.assertFalse(any(c[1] == "save_qc_batch" for c in self.api.calls))

    def test_same_basket_rejected(self):
        self.prepare()
        with self.assertRaises(CommandError):
            self.command("qc chạy RIB1 RIB1")

    def test_read_failure_can_resume_without_repeating_qc(self):
        self.prepare()
        self.api.lose = "search_sku_checked_list"
        self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(len(self.api.saved), 2)
        self.assertEqual(len(self.api.judged), 2)
        self.assertEqual(len(self.api.received), 2)

    def test_receiving_timeout_reconciles_and_finishes_in_same_run(self):
        self.prepare()
        self.api.lose = "save_received_item"
        self.assertTrue(self.command("qc chạy RIBGOOD RIBDAME")["ok"])
        self.assertEqual(len(self.api.received), 2)
        self.assertEqual(sum(c[1] == "save_received_item" for c in self.api.calls), 2)
        count = len(self.api.calls)
        self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(len(self.api.calls), count)

    def test_receiving_timeout_wrong_basket_evidence_never_reports_success(self):
        self.prepare()
        original = self.api.handle

        def handle(area, action, p, b):
            result = original(area, action, p, b)
            if area == "receiving" and action == "save_received_item":
                self.api.received[-1] = dict(self.api.received[-1])
                self.api.received[-1]["device_id"] = "RIBOTHER"
            return result

        self.api.handle = handle
        self.api.lose = "save_received_item"
        for _ in range(2):
            with self.assertRaises(CommandError):
                self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(len(self.api.received), 1)

    def test_receiving_reconciliation_survives_restart(self):
        self.prepare()
        original = self.api.handle
        offline = [True]

        def handle(area, action, p, b):
            if (
                action == "get_working_list"
                and area == "receiving"
                and self.api.received
                and offline[0]
            ):
                raise TimeoutError("offline during reconciliation")
            return original(area, action, p, b)

        self.api.handle = handle
        self.api.lose = "save_received_item"
        # Receiving now waits until success or operator Stop. Simulate Stop
        # while offline, then reopen the persisted draft with the network back.
        with patch.object(threading.Event, "wait", return_value=True):
            self.command("qc chạy RIBGOOD RIBDAME")
        offline[0] = False
        self.assertTrue(self.command("qc chạy RIBGOOD RIBDAME")["ok"])
        self.assertEqual(len(self.api.received), 2)

    def test_receiving_retries_beyond_three_until_done(self):
        self.prepare()
        original = ri_qc.Flow.run_order
        attempts = []
        def rejected(flow, api, baskets, awb, order, stage=None):
            if stage == 'receiving':
                attempts.append(awb)
                if len(attempts) <= 5:
                    raise ri_qc.WmsListChanged()
            return original(flow, api, baskets, awb, order, stage=stage)
        with patch.object(ri_qc.Flow, 'run_order', rejected), patch.object(threading.Event, 'wait', return_value=False):
            self.assertTrue(self.command('qc chạy RIBGOOD RIBDAME')['ok'])
        self.assertEqual(len(attempts), 6)
        self.assertEqual(len(self.api.saved), 2)
        self.assertTrue(self.command('qc chạy RIBGOOD RIBDAME')['ok'])
        self.assertEqual(len(self.api.saved), 2)
        self.assertEqual(len(self.api.received), 2)

    def test_selected_batch_preserves_unselected_order(self):
        self.prepare()
        with closing(sqlite3.connect(self.db)) as cx, cx:
            draft = json.loads(cx.execute("SELECT data FROM ri_qc_drafts").fetchone()[0])
            other = copy.deepcopy(draft["orders"]["SPXVN1"])
            other["asn"] = "RIVNDL2"
            other["task"] = "QCVNDL2"
            other["entries"] = []
            draft["orders"]["SPXVN2"] = other
            cx.execute("UPDATE ri_qc_drafts SET data=?", (json.dumps(draft),))
        self.assertTrue(self.command("qc chạy RIBGOOD RIBDAME orders SPXVN1")["ok"])
        draft = self.command("qc danh sách")["data"]["qc_draft"]
        self.assertTrue(draft["orders"]["SPXVN1"]["done"])
        self.assertEqual(draft["orders"]["SPXVN2"], other)
        self.assertEqual(draft["state"], "draft")

    def test_selected_batch_rejects_missing_order_before_writes(self):
        self.prepare()
        with self.assertRaises(CommandError):
            self.command("qc chạy RIBGOOD RIBDAME orders MISSING")
        self.assertEqual(self.api.saved, [])

    def test_read_failure_retry_is_bounded(self):
        self.prepare()
        original = self.api.handle

        def handle(area, action, p, b):
            if action == "search_sku_checked_list":
                raise TimeoutError("offline")
            return original(area, action, p, b)

        self.api.handle = handle
        with self.assertRaises(CommandError):
            self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(sum(c[1] == "search_sku_checked_list" for c in self.api.calls), 3)
        self.assertEqual(len(self.api.saved), 2)

    def test_receive_read_failure_resumes_after_confirm(self):
        self.prepare()
        self.api.lose = "get_to_receive_item_list"
        self.command("qc chạy RIBGOOD RIBDAME")
        self.assertEqual(sum(c[1] == "confirm_judge" for c in self.api.calls), 1)
        self.assertEqual(sum(c[1] == "check_is_all_judged" for c in self.api.calls), 1)

    def test_receive_duplicate_rows_block_before_receiving(self):
        self.prepare()
        original = self.api.handle

        def duplicate(area, action, p, b):
            result = original(area, action, p, b)
            if action == "get_to_receive_item_list":
                result["list"] += copy.deepcopy(result["list"])
                result["total"] = len(result["list"])
            return result

        self.api.handle = duplicate
        with self.assertRaises(CommandError):
            self.command("qc chạy RIBGOOD RIBDAME")
        self.assertFalse(self.api.received)

    def test_receiving_rejects_wrong_asn_or_sku_before_write(self):
        for field, value in [('inbound_id', 'RIVNDL_OTHER'), ('sku_id', '99_99')]:
            with self.subTest(field=field):
                self.db = str(Path(self.tmp.name) / f'identity-{field}.db')
                self.api = FakeWms()
                self.prepare()
                original = self.api.handle
                def mismatch(area, action, p, b):
                    result = original(area, action, p, b)
                    if action == 'get_to_receive_item_list':
                        for item in result['list']:
                            item[field] = value
                    return result
                self.api.handle = mismatch
                with self.assertRaises(CommandError):
                    self.command('qc chạy RIBGOOD RIBDAME')
                self.assertFalse(self.api.received)

    def test_pagination_total_change_has_distinct_error_type(self):
        class ChangingList:
            def ri_qc_request(self, area, action, params=None, body=None):
                return dict(retcode=0, data=dict(total=2 if params['pageno'] == 1 else 3,
                                                list=[{'item_no': str(params['pageno'])}]))
        with self.assertRaises(ri_qc.WmsListChanged):
            ri_qc.rows(ChangingList(), 'receiving', 'get_to_receive_item_list', {})

    def test_damage_degree_outside_bands_is_rejected(self):
        self.command("qc xem VNDL SPXVN1")
        with self.assertRaises(CommandError):
            self.command("qc dame SPXVN1 12_34 2 wh 71 | RÁCH | LỖI WH")

    def test_all_damage_bands_reach_qc_judging_receiving(self):
        for code in range(1, 11):
            with self.subTest(code=code):
                self.api = FakeWms()
                self.db = str(Path(self.tmp.name) / f"degree-{code}.db")
                self.command("qc xem VNDL SPXVN1")
                self.command(f"qc dame SPXVN1 12_34 2 wh {code * 10} | RÁCH | LỖI WH")
                self.assertTrue(self.command("qc chạy RIBGOOD RIBDAME")["ok"])
                self.assertEqual(self.api.saved[0]["damage_degree"], code)
                self.assertEqual(len(self.api.judged), 1)
                self.assertEqual(len(self.api.received), 1)

    def test_both_warehouses(self):
        self.api = FakeWms("VNDB")
        self.command("qc xem VNDB SPXVN1")
        self.command("qc good SPXVN1 12_34 2")
        self.assertTrue(self.command("qc chạy RIB1 RIB2")["ok"])

    def test_dates_are_submitted_for_good_and_damage_both_warehouses(self):
        for site in ("VNDL", "VNDB"):
            with self.subTest(site=site):
                self.db = str(Path(self.tmp.name) / (site + ".db"))
                self.api = FakeWms(site)
                self.api.lifecycle = 730
                self.api.dates = dict(production_date=1767200400, expiration_date=1830272400)
                result = self.command("qc xem " + site + " SPXVN1")
                saved = result["data"]["qc_draft"]["orders"]["SPXVN1"]["skus"]["12_34"]
                self.assertEqual(saved["production_date"], 1767200400)
                self.command("qc good SPXVN1 12_34 1")
                self.command("qc dame SPXVN1 12_34 1 wh 100 | RÁCH | LỖI WH")
                self.command("qc chạy RIB1 RIB2")
                for payload in self.api.saved:
                    self.assertEqual(payload["production_date"], 1767200400)
                    self.assertEqual(payload["expiration_date"], 1830272400)
                    self.assertEqual(payload["lifecycle"], 730)

    def test_date_change_before_run_stops_before_writes(self):
        self.prepare()
        self.api.dates["expiration_date"] = 1830272400
        with self.assertRaises(CommandError):
            self.command("qc chạy RIB1 RIB2")
        self.assertFalse(self.api.saved)

    def test_preview_refreshes_dates_and_preserves_lifecycle(self):
        self.command("qc xem VNDL SPXVN1")
        self.api.dates = dict(production_date=1791158400, expiration_date=1884470400)
        self.api.lifecycle = 365
        result = self.command("qc xem VNDL SPXVN1")
        info = result["data"]["qc_draft"]["orders"]["SPXVN1"]["skus"]["12_34"]
        self.assertEqual(info["production_date"], 1791158400)
        self.assertEqual(info["expiration_date"], 1884470400)
        self.assertEqual(info["lifecycle"], 365)

    def test_empty_dates_stay_empty_when_wms_accepts(self):
        self.assertEqual(ri_qc.qc_dates({}), dict(production_date=None, expiration_date=None))
        self.prepare()
        self.command("qc chạy RIB1 RIB2")
        for payload in self.api.saved:
            self.assertEqual(payload["production_date"], 0)
            self.assertEqual(payload["expiration_date"], 0)
            self.assertEqual(payload["lifecycle"], 0)
            self.assertEqual(payload["lifecycle"], 0)

    def test_date_fallback_finishes_in_same_run(self):
        cases = [({}, 0), ({}, 450),
                 (dict(production_date=0, expiration_date=0), 0),
                 (dict(production_date=0, expiration_date=0), 450),
                 (dict(production_date=1791158400, expiration_date=1884470400), 365),
                 (dict(production_date=1791158400, expiration_date=1822694400), 0),
                 (dict(production_date=0, expiration_date=1822694400), 365)]
        for index, (dates, lifecycle) in enumerate(cases):
            with self.subTest(index=index):
                self.db = str(Path(self.tmp.name) / f'auto-date-{index}.db')
                self.api = FakeWms()
                self.api.dates = dates
                self.api.lifecycle = lifecycle
                self.prepare()
                original = self.api.ri_qc_request
                attempts = []
                def validate(area, action, **kwargs):
                    if action == 'save_qc_batch':
                        attempts.append(copy.deepcopy(kwargs['body']))
                        if len(attempts) == 1:
                            return dict(retcode=-200001, data=None, message=
                                        'GRPC ERROR: Lifecycle is not equal to Expiration Date - Production Date')
                    return original(area, action, **kwargs)
                with patch.object(self.api, 'ri_qc_request', validate):
                    self.assertTrue(self.command('qc chạy RIB1 RIB2')['ok'])
                self.assertEqual(len(attempts), 3)  # Original Good, corrected Good, Dame.
                for field in ('production_date', 'expiration_date'):
                    self.assertEqual(attempts[0][field], dates.get(field))
                self.assertEqual(attempts[0]['lifecycle'], lifecycle)
                self.assertEqual(len(self.api.saved), 2)
                self.assertEqual(len(self.api.received), 2)
                expected_life = lifecycle or (365 if any(dates.values()) else 1095)
                for saved in self.api.saved:
                    self.assertEqual(saved['lifecycle'], expected_life)
                    self.assertGreater(saved['production_date'], 0)
                    self.assertEqual(saved['expiration_date'] - saved['production_date'], expected_life * 86400)

    def test_date_fallback_is_attempted_only_once(self):
        self.prepare()
        original = self.api.ri_qc_request
        attempts = []
        def reject(area, action, **kwargs):
            if action == 'save_qc_batch':
                attempts.append(kwargs['body'])
                return dict(retcode=-200001, data=None, message='Production Date is required')
            return original(area, action, **kwargs)
        with patch.object(self.api, 'ri_qc_request', reject):
            for _ in range(2):
                with self.assertRaises(CommandError):
                    self.command('qc chạy RIB1 RIB2')
        self.assertEqual(len(attempts), 2)

    def test_non_date_grpc_error_is_not_retried(self):
        self.prepare()
        original = self.api.ri_qc_request
        attempts = []
        def reject(area, action, **kwargs):
            if action == 'save_qc_batch':
                attempts.append(kwargs['body'])
                return dict(retcode=-200001, data=None, message='GRPC ERROR: Permission denied')
            return original(area, action, **kwargs)
        with patch.object(self.api, 'ri_qc_request', reject):
            for _ in range(2):
                with self.assertRaises(CommandError):
                    self.command('qc chạy RIB1 RIB2')
        self.assertEqual(len(attempts), 1)

    def test_date_error_with_changed_wms_quantity_is_not_retried(self):
        self.prepare()
        original = self.api.ri_qc_request
        attempts = []
        def reject(area, action, **kwargs):
            if action == 'save_qc_batch':
                attempts.append(kwargs['body'])
                self.api.saved.append(kwargs['body'])
                return dict(retcode=-200001, data=None, message='Expiration Date is required')
            return original(area, action, **kwargs)
        with patch.object(self.api, 'ri_qc_request', reject):
            with self.assertRaises(CommandError):
                self.command('qc chạy RIB1 RIB2')
        self.assertEqual(len(attempts), 1)

    def test_missing_dates_preserve_existing_lifecycle(self):
        result = ri_qc.qc_date_payload(dict(lifecycle=450), correct=True)
        self.assertEqual(result['lifecycle'], 450)
        self.assertEqual(result['expiration_date'] - result['production_date'], 450 * 86400)
        self.assertEqual((result['production_date'] + 7 * 3600) % 86400, 0)

    def test_zero_date_rule_matrix_after_rejection(self):
        start = 1791158400
        end = start + 450 * 86400
        for production in (0, start):
            for expiration in (0, end):
                for life in (0, 450):
                    source = dict(production_date=production,
                                  expiration_date=expiration, lifecycle=life)
                    with self.subTest(**source):
                        # The default WMS attempt precedes every fallback case.
                        self.assertEqual(ri_qc.qc_date_payload(source), source)
                        if life == 0 and bool(production) != bool(expiration):
                            with self.assertRaises(CommandError):
                                ri_qc.qc_date_payload(source, correct=True)
                            continue
                        result = ri_qc.qc_date_payload(source, correct=True)
                        expected_life = life or (450 if production and expiration else 1095)
                        self.assertEqual(result['lifecycle'], expected_life)
                        self.assertEqual(result['expiration_date'] - result['production_date'],
                                         expected_life * 86400)
                        if production:
                            self.assertEqual(result['production_date'], production)
                        elif expiration:
                            self.assertEqual(result['expiration_date'], expiration)
                        else:
                            self.assertGreater(result['production_date'], 0)
                            self.assertEqual((result['production_date'] + 7 * 3600) % 86400, 0)

    def test_only_one_date_is_kept_without_inference(self):
        self.assertEqual(
            ri_qc.qc_dates({"production_date": 1767200400, "expiration_date": 0}),
            dict(production_date=1767200400, expiration_date=0),
        )

    def test_lifecycle_preserves_wms_value_even_when_dates_differ(self):
        result = ri_qc.qc_date_payload(dict(production_date=1791158400,
                                          expiration_date=1884470400, lifecycle=365), correct=True)
        self.assertEqual(result['lifecycle'], 365)
        self.assertEqual(result['production_date'], 1791158400)
        self.assertEqual(result['expiration_date'], 1791158400 + 365 * 86400)

    def test_expiry_is_recomputed_with_missing_or_stale_default(self):
        for expiry in (None, 0, 1791158399, 1884470401):
            with self.subTest(expiry=expiry):
                result = ri_qc.qc_date_payload(dict(production_date=1791158400,
                                                  expiration_date=expiry, lifecycle=365), correct=True)
                self.assertEqual(result, dict(production_date=1791158400,
                                             expiration_date=1822694400, lifecycle=365))

    def test_invalid_date_pairs_block_before_qc(self):
        for dates in (dict(production_date=1791158400),
                      dict(production_date=1791158400, expiration_date=1791158399),
                      dict(production_date=1791158400, expiration_date=1791244801)):
            with self.subTest(dates=dates), self.assertRaises(CommandError):
                ri_qc.qc_date_payload(dates, correct=True)

    def test_missing_expiry_is_submitted_unchanged_first(self):
        self.api.dates = dict(production_date=1791158400, expiration_date=0)
        self.prepare()
        self.command('qc chạy RIB1 RIB2')
        self.assertEqual(self.api.saved[0]['expiration_date'], 0)

    def test_backup_basket_command_parse_and_fallback_on_260019(self):
        req = default_registry().parse("qc chạy RIBGOOD RIBDAME backup RIBBACKUP turbo 5")
        self.assertEqual(req.args["good_basket"].upper(), "RIBGOOD")
        self.assertEqual(req.args["dame_basket"].upper(), "RIBDAME")
        self.assertEqual(req.args["backup_basket"].upper(), "RIBBACKUP")
        self.assertEqual(req.args["workers"], "5")

        self.prepare()
        original = self.api.ri_qc_request

        def reject_primary(area, action, **kwargs):
            if action == "save_received_item" and (kwargs.get("body") or {}).get("device_id") == "RIBGOOD":
                return {"retcode": -260019, "message": "basket full"}
            return original(area, action, **kwargs)

        self.api.ri_qc_request = reject_primary
        result = self.command("qc chạy RIBGOOD RIBDAME backup RIBBACKUP")
        self.assertTrue(result["ok"])
        self.assertTrue(any(r.get("device_id") == "RIBBACKUP" for r in self.api.received))

    def test_260019_error_message_is_clear_when_no_backup(self):
        self.prepare()
        original = self.api.ri_qc_request

        def reject(area, action, **kwargs):
            if action == "save_received_item":
                return {"retcode": -260019, "message": "basket full"}
            return original(area, action, **kwargs)

        self.api.ri_qc_request = reject
        with self.assertRaises(CommandError):
            self.command("qc chạy RIBGOOD RIBDAME")
        draft = self.command("qc danh sách")["data"]["qc_draft"]
        error = draft["orders"]["SPXVN1"]["error"]
        self.assertIn("-260019", error)
        self.assertIn("rổ có thể đã đầy/đóng", error)


if __name__ == "__main__":
    unittest.main()
