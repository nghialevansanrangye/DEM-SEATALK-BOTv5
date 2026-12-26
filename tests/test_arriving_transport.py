import unittest
from unittest.mock import Mock, patch

from dem_bot.direct_wms import DirectWms, BASE
from dem_bot.arriving_wms import ArrivalConnection


class ArrivingTransportTests(unittest.TestCase):
    def test_qc_task_is_resolved_when_scan_only_returns_asn(self):
        api = Mock()
        api.ri_qc_request.side_effect = [
            {'retcode': 0, 'data': {'list': [{'asn': 'RIVNDL123456'}]}},
            {'retcode': 0, 'data': {'task_id': 'QCVNDL123456'}},
        ]
        self.assertEqual(ArrivalConnection(api).confirmed('SPXVN123456A', 'VNDL', 'RIVNDL123456'), 'RIVNDL123456')
        api.ri_qc_request.assert_called_with('riqc', 'search_asn', params={'asn': 'RIVNDL123456'})
        api.arriving_request.assert_not_called()

    def test_other_warehouse_task_does_not_confirm_arrival(self):
        api = Mock()
        api.ri_qc_request.side_effect = [
            {'retcode': 0, 'data': {'asn': 'RIVNDL123456'}},
            {'retcode': 0, 'data': {'task_id': 'QCVNDB123456'}},
        ]
        self.assertEqual(ArrivalConnection(api).confirmed('SPXVN123456A', 'VNDL', 'RIVNDL123456'), '')

    def setUp(self):
        self.api = DirectWms("offline-owner", lambda: {})
        self.api._ready = True
        self.api.site = "VNDL"
        self.api.account = "offline"
        self.api.session.cookies.set("wms_device_id", "RIB-UNCHANGED")
        self.addCleanup(self.api.session.close)

    def test_only_arrival_endpoints_and_existing_basket_is_untouched(self):
        before = list(self.api.session.cookies)
        with patch.object(self.api, "_json", return_value={"retcode": 0}) as request:
            self.api.arriving_request("scan", {"sheet_id": "SPXVN123456A", "wh_code": "VNDL"})
            ArrivalConnection(self.api).accept("RIVNDL123456", "42", "Damage")
        self.assertEqual([c.args[0] for c in request.call_args_list], ["POST", "POST"])
        self.assertEqual(
            [c.args[1] for c in request.call_args_list],
            [
                BASE + "/api/apps/process/returninbound/arrival/scan_sheet_id",
                BASE + "/api/apps/process/returninbound/arrival/create_accept_reject_arrival",
            ],
        )
        self.assertEqual(list(self.api.session.cookies), before)

    def test_invalid_action_wrong_warehouse_and_qc_preview_cannot_write(self):
        with patch.object(self.api, "_json") as request:
            for action, body in (("delete", {}), ("scan", {"wh_code": "VNDB"}), ("scan", None)):
                with self.assertRaises(ValueError):
                    self.api.arriving_request(action, body)
            self.api._qc_read_only = True
            with self.assertRaises(ValueError):
                self.api.arriving_request("accept", {})
            request.assert_not_called()

    def test_arriving_referer_does_not_change_existing_qc_referer(self):
        response = Mock(status_code=200)
        response.iter_content.return_value = [b'{"retcode":0}']
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        with patch.object(self.api.session, "request", return_value=context) as request:
            for path, referer in (
                ("arrival/scan_sheet_id", "arrving"),
                ("riqc/scan_sheet_id", "qc"),
            ):
                self.api._request_once(
                    "POST", BASE + "/api/apps/process/returninbound/" + path, body={}
                )
                self.assertEqual(
                    request.call_args.kwargs["headers"]["Referer"],
                    BASE + "/v2/returninbound/" + referer,
                )


if __name__ == "__main__":
    unittest.main()
