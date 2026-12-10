import tempfile
import unittest
import threading
import base64
from unittest.mock import Mock, patch
from pathlib import Path
from contextlib import contextmanager

from dem_bot.arriving import ArrivingService
from dem_bot.arriving_wms import ArrivalConnection, ArrivalRejected, ArrivingGateway
from dem_bot import arriving_files


class Gateway:
    def __init__(self):
        self.user = "account-a"
        self.posts = []
        self.lost = False
        self.arrived = False

    def account(self):
        return self.user

    @contextmanager
    def scope(self, site, account):
        if account != self.user:
            raise ValueError("Tài khoản đã thay đổi.")
        yield self

    def scan(self, code, site):
        return {"asn": "RI" + site + "123456", "channel": "50021"}

    def confirmed(self, code, site, asn=""):
        return (asn or "RI" + site + "123456") if self.arrived else ""

    def accept(self, asn, channel, quality):
        self.posts.append((asn, quality))
        if self.lost:
            raise TimeoutError()


class ArrivingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "arriving.sqlite3"
        self.gateway = Gateway()
        self.service = ArrivingService(self.path, self.gateway)

    def tearDown(self):
        self.service.close()
        self.tmp.cleanup()

    def add(self, code="SPXVN123456A", quality="Good"):
        return self.service.request(
            "add", {"codes": [code], "site": "VNDL", "quality": quality, "carrier": "SPX"}
        )

    def run_batch(self):
        self.service.request("run", {})
        self.service.thread.join(3)
        self.assertFalse(self.service.thread.is_alive())
        return self.service.request("status", {})["rows"]

    def test_damage_and_duplicate_and_resume(self):
        self.add(quality="Damage")
        self.add()
        self.assertEqual(len(self.service.request("status", {})["rows"]), 1)
        self.assertEqual(self.run_batch()[0]["state"], "done")
        self.run_batch()
        self.assertEqual(self.gateway.posts, [("RIVNDL123456", "Damage")])

    def test_uncertain_write_never_replayed_even_after_restart(self):
        self.add()
        self.gateway.lost = True
        self.assertEqual(self.run_batch()[0]["state"], "uncertain")
        self.service.close()
        self.service = ArrivingService(self.path, self.gateway)
        self.run_batch()
        self.assertEqual(len(self.gateway.posts), 1)
        self.gateway.arrived = True
        self.assertEqual(self.run_batch()[0]["state"], "done")
        self.assertEqual(len(self.gateway.posts), 1)

    def test_account_isolation(self):
        self.add()
        self.gateway.user = "account-b"
        self.assertEqual(self.service.request("status", {})["rows"], [])
        self.gateway.user = "account-a"
        self.assertEqual(len(self.service.request("status", {})["rows"]), 1)

    def test_invalid_batch_is_atomic(self):
        with self.assertRaises(ValueError):
            self.service.request(
                "add",
                {
                    "codes": ["SPXVN123456A", "<script>"],
                    "site": "VNDL",
                    "quality": "Good",
                    "carrier": "SPX",
                },
            )
        self.assertEqual(self.service.request("status", {})["rows"], [])

    def test_scan_during_run_waits_for_next_batch_and_stop_finishes_current(self):
        entered, release = threading.Event(), threading.Event()
        accept = self.gateway.accept

        def slow(*args):
            entered.set()
            self.assertTrue(release.wait(3))
            accept(*args)

        self.gateway.accept = slow
        self.add()
        self.service.request("run", {})
        try:
            self.assertTrue(entered.wait(2))
            self.add("SPXVN654321B")
            self.service.request("stop", {})
            with self.assertRaises(ValueError):
                self.service.request("run", {})
            with self.assertRaises(ValueError):
                self.service.request("remove", {"id": "irrelevant"})
        finally:
            release.set()
            self.service.thread.join(3)
        rows = self.service.request("status", {})["rows"]
        self.assertEqual([r["state"] for r in rows], ["done", "pending"])
        self.assertEqual(len(self.gateway.posts), 1)

    def test_alias_same_asn_is_not_submitted_twice(self):
        self.add()
        self.add("SPXVN654321B")
        self.assertEqual([r["state"] for r in self.run_batch()], ["done", "done"])
        self.assertEqual(len(self.gateway.posts), 1)

    def test_rejected_write_can_retry_but_unknown_response_cannot(self):
        self.add()
        original = self.gateway.accept
        self.gateway.accept = Mock(side_effect=ArrivalRejected("WMS từ chối, mã 12."))
        self.assertEqual(self.run_batch()[0]["state"], "error")
        self.gateway.accept = original
        self.assertEqual(self.run_batch()[0]["state"], "done")

    def test_auto_does_not_choose_first_of_two_warehouses(self):
        self.service.request(
            "add", {"codes": ["SPXVN123456A"], "site": "AUTO", "quality": "Good", "carrier": "SPX"}
        )
        self.assertEqual(self.run_batch()[0]["state"], "error")
        self.assertEqual(self.gateway.posts, [])

    def test_auto_falls_back_only_on_explicit_rejection_and_verifies_actual_site(self):
        def scan(code, site):
            if site == "VNDL":
                raise ArrivalRejected("not found")
            return {"asn": "RIVNDB123456", "channel": "42"}

        self.gateway.scan = scan
        self.service.request(
            "add", {"codes": ["SPXVN123456A"], "site": "AUTO", "quality": "Good", "carrier": "SPX"}
        )
        row = self.run_batch()[0]
        self.assertEqual((row["state"], row["site"]), ("done", "VNDB"))
        self.assertEqual(self.gateway.posts, [("RIVNDB123456", "Good")])

    def test_account_change_during_lookup_blocks_write(self):
        def scan(code, site):
            self.gateway.user = "account-b"
            return {"asn": "RIVNDL123456", "channel": "42"}

        self.gateway.scan = scan
        self.add()
        self.run_batch()
        self.assertEqual(self.gateway.posts, [])
        self.gateway.user = "account-a"
        self.assertEqual(self.service.request("status", {})["rows"][0]["state"], "error")

    def test_edit_archive_and_readd_keep_receipt(self):
        row = self.add()["rows"][0]
        self.service.request("edit", {"id": row["id"], "quality": "Damage"})
        self.run_batch()
        with self.assertRaises(ValueError):
            self.service.request("edit", {"id": row["id"], "quality": "Good"})
        with self.assertRaises(ValueError):
            self.service.request("remove", {"id": row["id"]})
        self.service.request("archive", {})
        self.assertEqual(self.service.request("status", {})["rows"], [])
        self.add()
        self.assertEqual(self.run_batch()[0]["state"], "done")
        self.assertEqual(len(self.gateway.posts), 1)

    def test_recovery_preserves_committed_intent(self):
        row = self.add()["rows"][0]
        row.update(site="VNDL", asn="RIVNDL123456", channel="42")
        self.service.repository.update(row["id"], site=row["site"], asn=row["asn"], channel="42")
        self.assertEqual(self.service.repository.reserve(row), "reserved")
        self.service.close()
        self.service = ArrivingService(self.path, self.gateway)
        self.assertEqual(self.run_batch()[0]["state"], "uncertain")
        self.assertEqual(self.gateway.posts, [])

    def test_import_preview_export_no_wms_writes(self):
        template = self.service.request("template", {})
        preview = self.service.request("import", {"kind": "xlsx", "content": template["content"]})
        self.assertEqual(preview["codes"], ["SPXVN123456A"])
        self.assertEqual(self.service.request("status", {})["rows"], [])
        self.add()
        export = self.service.request("export", {})
        self.assertEqual(
            arriving_files.preview({"kind": "xlsx", "content": export["content"]}), ["SPXVN123456A"]
        )
        self.assertEqual(self.gateway.posts, [])
        for value in ("wrong column\nSPXVN123456A", "Vận đơn,LM Tracking\nA,B"):
            with self.assertRaises(ValueError):
                arriving_files.preview(
                    {"kind": "csv", "content": base64.b64encode(value.encode()).decode()}
                )

    def test_already_arrived_requires_read_evidence_and_no_write(self):
        self.gateway.scan = Mock(side_effect=ArrivalRejected("not pending"))
        self.gateway.arrived = True
        self.add()
        self.assertEqual(self.run_batch()[0]["state"], "done")
        self.assertEqual(self.gateway.posts, [])

    def test_stop_during_lookup_prevents_new_post(self):
        def scan(code, site):
            self.service.stop_event.set()
            return {"asn": "RIVNDL123456", "channel": "42"}

        self.gateway.scan = scan
        self.add()
        self.assertEqual(self.run_batch()[0]["state"], "pending")
        self.assertEqual(self.gateway.posts, [])

    def test_uncertain_receipt_also_blocks_alias(self):
        self.add()
        self.add("SPXVN654321B")
        self.gateway.lost = True
        self.assertEqual([r["state"] for r in self.run_batch()], ["uncertain", "uncertain"])
        self.assertEqual(len(self.gateway.posts), 1)

    def test_retry_does_not_include_new_pending_scans(self):
        self.add()
        self.gateway.lost = True
        self.run_batch()
        self.add("SPXVN654321B")
        self.service.request("retry", {})
        self.service.thread.join(3)
        self.assertEqual(
            [r["state"] for r in self.service.request("status", {})["rows"]],
            ["uncertain", "pending"],
        )
        self.assertEqual(len(self.gateway.posts), 1)

    def test_final_persist_failure_retains_uncertainty_not_success(self):
        self.add()
        with patch.object(self.service.repository, "finish", side_effect=OSError("disk full")):
            self.assertEqual(self.run_batch()[0]["state"], "uncertain")
        self.run_batch()
        self.assertEqual(len(self.gateway.posts), 1)


class ArrivalProtocolTests(unittest.TestCase):
    def test_conflicting_asn_and_zero_task_are_not_confirmation(self):
        api = Mock()
        connection = ArrivalConnection(api)
        for data in (
            {"asn": "RIVNDL123456", "task_id": "0"},
            {"asn": "RIVNDL123456", "task_id": -1},
            {"asn": "RIVNDL123456", "list": [{"asn_id": "RIVNDL999999", "task_id": "QC123"}]},
        ):
            api.ri_qc_request.return_value = {"retcode": 0, "data": data}
            self.assertEqual(connection.confirmed("SPXVN123456A", "VNDL"), "")

    def test_good_damage_payload_has_no_basket_or_qc_mutation(self):
        api = Mock()
        api.arriving_request.return_value = {"retcode": 0, "data": {}}
        connection = ArrivalConnection(api)
        for quality, expected in (("Good", 0), ("Damage", 1)):
            connection.accept("RIVNDL123456", "42", quality)
            action, body = api.arriving_request.call_args.args
            self.assertEqual(action, "accept")
            self.assertEqual(body["asn_list"][0]["parcel_quality"], expected)
            self.assertEqual(body["return_channel_id"], "42")
            self.assertNotIn("device_id", body)
        api.ri_qc_request.assert_not_called()

    def test_scan_requires_unique_asn_real_channel_and_matching_context(self):
        good = {"asn_id": "RIVNDL123456", "return_channel_id": "42", "sheet_id": "SPXVN123456A"}
        api = Mock()
        connection = ArrivalConnection(api)
        api.arriving_request.return_value = {"retcode": 0, "data": {"list": [good]}}
        self.assertEqual(
            connection.scan("SPXVN123456A", "VNDL"), {"asn": "RIVNDL123456", "channel": "42"}
        )
        for data in (
            {},
            {"list": []},
            {"list": [good, good]},
            {"list": [{**good, "return_channel_id": None}]},
            {"list": [{**good, "asn_id": "RIVNDB123456"}]},
            {"list": [{**good, "sheet_id": "OTHER123"}]},
            {"list": [{**good, "inbound_id": "RIVNDL999999"}]},
            {"wh_code": "VNDB", "list": [good]},
        ):
            with self.subTest(data=data):
                api.arriving_request.return_value = {"retcode": 0, "data": data}
                with self.assertRaises(ValueError):
                    connection.scan("SPXVN123456A", "VNDL")

    def test_confirmation_requires_matching_qc_task_and_asn(self):
        api = Mock()
        connection = ArrivalConnection(api)
        good = {"asn": "RIVNDL123456", "task_id": "QC123"}
        api.ri_qc_request.return_value = {"retcode": 0, "data": good}
        self.assertEqual(
            connection.confirmed("SPXVN123456A", "VNDL", "RIVNDL123456"), "RIVNDL123456"
        )
        for data in (
            {},
            {"list": []},
            {**good, "task_id": None},
            {**good, "asn": "RIVNDL999999"},
            {**good, "asn": "RIVNDB123456"},
        ):
            api.ri_qc_request.return_value = {"retcode": 0, "data": data}
            self.assertEqual(connection.confirmed("SPXVN123456A", "VNDL", "RIVNDL123456"), "")
        api.arriving_request.assert_not_called()

    def test_invalid_response_is_uncertain_not_rejected(self):
        api = Mock()
        connection = ArrivalConnection(api)
        for response in (None, {}, {"retcode": False}, {"retcode": "0"}):
            api.arriving_request.return_value = response
            with self.assertRaises(ValueError) as caught:
                connection.accept("RIVNDL123456", "42", "Good")
            self.assertNotIsInstance(caught.exception, ArrivalRejected)

    def test_gateway_uses_owner_scope_and_rejects_account_change(self):
        api = Mock(account="a")
        gateway = ArrivingGateway("owner")

        @contextmanager
        def scope(site):
            from dem_bot import wms_sessions

            self.assertEqual(wms_sessions.request_owner.get(), "owner")
            yield

        with (
            patch("dem_bot.arriving_wms.wms_sessions.warehouse_scope", side_effect=scope),
            patch("dem_bot.arriving_wms.wms_sessions.desktop_opener", return_value=api),
        ):
            with gateway.scope("VNDL", "a") as connection:
                self.assertIs(connection.api, api)
            with self.assertRaises(ValueError):
                with gateway.scope("VNDL", "b"):
                    self.fail("must not enter")
        with patch(
            "dem_bot.arriving_wms.wms_sessions.status",
            return_value={"VNDL": {"account": "a", "connected": True}},
        ):
            self.assertEqual(gateway.account(), "a")


if __name__ == "__main__":
    unittest.main()
