import unittest
import json
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from dem_bot import handover, handover_spx, spx_session
from dem_bot.handover_spx import classify


class SpxStatusTests(unittest.TestCase):
    @staticmethod
    def _response(payload, status_code=200):
        result = Mock(status_code=status_code, is_redirect=False)
        result.__enter__ = Mock(return_value=result)
        result.__exit__ = Mock(return_value=False)
        if payload is not None:
            result.iter_content.return_value = [json.dumps(payload).encode()]
        return result

    def test_omitted_batch_orders_stay_unknown_without_aborting_remaining_orders(self):
        session = Mock()
        session.post.return_value = self._response(
            {
                "retcode": 0,
                "data": {
                    "page_no": 1,
                    "count": 50,
                    "total": 1,
                    "list": [
                        {
                            "shipment_id": "SPXVN02B",
                            "order_flow": 2,
                            "order_status": 6,
                            "display_status": 0,
                        }
                    ],
                },
            }
        )
        with patch.object(
            handover_spx, "load_config", return_value={"cookie": "x=y", "headers": {}}
        ):
            statuses = handover_spx.query("root", ["SPXVN01B", "SPXVN02B"], session=session)
        self.assertEqual(statuses["SPXVN01B"]["state"], "unknown")
        self.assertEqual(statuses["SPXVN02B"]["state"], "returned")
        message = handover_spx.bot_message(["SPXVN01B", "SPXVN02B"], [], statuses)
        self.assertIn("WH nhận thiếu: 1", message)
        self.assertIn("Chưa xác minh SPX: 1", message)

    def test_details_use_current_status_and_show_only_missing_extra_codes(self):
        details = handover_spx._details(
            {
                "display_status": 7,
                "order_info": {"order_flow": 2},
                "tracking_list": [
                    {"status": 6, "timestamp": 30, "message": "Parcel returned"},
                    {
                        "status": 7,
                        "timestamp": 10,
                        "message": "Old event",
                        "children": [
                            {"status": 7, "timestamp": 20, "message": "Parcel pending inbound"}
                        ],
                    },
                ],
            }
        )
        self.assertEqual(details["state"], "other")
        self.assertEqual(details["label"], "SPX status 7 — Parcel pending inbound")
        message = handover_spx.bot_message(
            [], ["SPXVN01B", "SPXVN02B"], {"SPXVN01B": details, "SPXVN02B": "returned"}
        )
        self.assertIn("SPXVN01B | SPX status 7 — Parcel pending inbound", message)
        self.assertNotIn("SPXVN02B", message)
        unknown_message = handover_spx.bot_message([], ["SPXVN03B"], {})
        self.assertNotIn("SPXVN03B", unknown_message)
        self.assertIn("Chưa xác minh SPX: 1", unknown_message)
        self.assertEqual(
            handover_spx._details({"display_status": 999, "order_info": {"order_flow": 2}})[
                "label"
            ],
            "SPX status 999",
        )

    def test_only_discrepancy_codes_are_looked_up(self):
        with patch.object(
            handover_spx, "query", return_value={"SPXVN01B": "returned", "SPXVN03B": "other"}
        ) as query:
            message = handover_spx.check_message(
                "root", ["SPXVN01B", "SPXVN02B"], ["SPXVN02B", "SPXVN03B"]
            )
        query.assert_called_once_with("root", {"SPXVN01B", "SPXVN03B"})
        self.assertNotIn("Chưa xác minh", message)
        self.assertNotIn("SPXVN02B", message)

    def test_status_classification_is_independent_of_mail_comparison(self):
        result = classify(
            ["SPXVN01B", "SPXVN02B", "SPXVN04B"],
            ["SPXVN02B", "SPXVN03B"],
            {
                "SPXVN01B": "returned",
                "SPXVN02B": "returned",
                "SPXVN03B": "other",
                "SPXVN04B": "other",
            },
        )
        self.assertEqual(result, {"missing": ["SPXVN01B"], "extra": ["SPXVN03B"], "unknown": []})

    def test_unknown_status_is_not_declared_missing_or_extra(self):
        self.assertEqual(
            classify(["SPXVN01B"], ["SPXVN02B"], {}),
            {"missing": [], "extra": [], "unknown": ["SPXVN01B", "SPXVN02B"]},
        )

    def test_query_uses_only_requested_ids_strips_ephemeral_headers_and_fails_closed(self):
        session = Mock()
        session.post.return_value = self._response(
            {
                "retcode": 0,
                "data": {
                    "page_no": 1,
                    "count": 50,
                    "total": 1,
                    "list": [
                        {
                            "shipment_id": "SPXVN01B",
                            "order_flow": 2,
                            "order_status": 6,
                            "display_status": 0,
                        }
                    ],
                },
            }
        )
        with patch.object(
            handover_spx,
            "load_config",
            return_value={
                "cookie": "spx_uk=secret; spx_uid=1; csrftoken=csrf; spx-admin-device-id=device",
                "headers": {
                    "x-sap-ri": "captured",
                    "x-sap-sec": "captured-sec",
                    "pg-i": "captured-pg",
                    "1234abcd": "opaque",
                },
            },
        ):
            statuses = handover_spx.query("root", ["SPXVN01B"], session=session)
        self.assertEqual(statuses["SPXVN01B"]["state"], "returned")
        self.assertEqual(statuses["SPXVN01B"]["label"], "Return SOC Returned")
        sent_kwargs = session.post.call_args.kwargs
        self.assertEqual(sent_kwargs["json"]["search_id_list"], ["SPXVN01B"])
        self.assertEqual(sent_kwargs["headers"]["1234abcd"], "opaque")
        self.assertNotIn("x-sap-ri", sent_kwargs["headers"])
        self.assertNotIn("x-sap-sec", sent_kwargs["headers"])
        self.assertNotIn("pg-i", sent_kwargs["headers"])
        self.assertFalse(sent_kwargs["allow_redirects"])
        self.assertNotIn(
            "secret", handover_spx.bot_message(["SPXVN01B", "SPXVN03B"], ["SPXVN02B"], statuses)
        )

    def test_expired_session_cannot_be_mistaken_for_other_status(self):
        session = Mock()
        session.post.return_value = self._response(None, status_code=403)
        with patch.object(
            handover_spx,
            "load_config",
            return_value={"cookie": "spx_uk=x; csrftoken=y", "headers": {}},
        ):
            with self.assertRaisesRegex(ValueError, "HTTP 403"):
                handover_spx.query("root", ["SPXVN01B"], session=session)

    def test_malformed_or_other_flow_is_not_returned(self):
        self.assertEqual(
            handover_spx._status({"order_info": {"order_flow": 1}, "display_status": 6}), "other"
        )
        self.assertEqual(
            handover_spx._status(
                {
                    "order_info": {"order_flow": 2},
                    "display_status": 0,
                    "tracking_list": [{"status": 6, "message": "Parcel returned"}],
                }
            ),
            "other",
        )
        self.assertEqual(
            handover_spx._status({"order_flow": 2, "order_status": 6, "display_status": 0}),
            "returned",
        )
        self.assertEqual(
            handover_spx._details(
                {
                    "order_flow": 2,
                    "order_status": 69,
                    "display_status": 0,
                    "current_station_name": "43-KTM Dak Ha Hub",
                }
            )["label"],
            "SPX status 69 — 43-KTM Dak Ha Hub",
        )
        for row in (
            {"display_status": 6},
            {"order_info": {"order_flow": 2}, "display_status": True},
            {"order_info": {"order_flow": 2}, "display_status": -1},
            {"order_flow": 2, "order_status": -1},
        ):
            with self.assertRaises(spx_session.SpxError):
                handover_spx._status(row)

    def test_notification_groups_codes_under_the_right_heading(self):
        message = handover_spx.bot_message(
            ["SPXVN01B"], ["SPXVN02B"], {"SPXVN01B": "returned", "SPXVN02B": "other"}
        )
        self.assertLess(message.index("WH nhận thiếu"), message.index("SPXVN01B"))
        self.assertLess(message.index("SPXVN01B"), message.index("WH nhận dư"))
        self.assertLess(message.index("WH nhận dư"), message.index("SPXVN02B"))

    def test_batches_are_queried_paginated_retried_and_unexpected_order_is_rejected(self):
        codes = [f"SPXVN{i:03}B" for i in range(60)]
        session = Mock()

        def post(url, **kwargs):
            body = kwargs["json"]
            batch = body["search_id_list"]
            page_no = body["page_no"]
            half = len(batch) // 2
            slice_codes = batch[:half] if page_no == 1 else batch[half:]
            rows = [
                {"shipment_id": code, "order_flow": 2, "order_status": 6, "display_status": 0}
                for code in slice_codes
            ]
            return self._response(
                {
                    "retcode": 0,
                    "data": {"page_no": page_no, "count": half, "total": len(batch), "list": rows},
                }
            )

        calls = {"n": 0}

        def post_with_retry(url, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return self._response(None, status_code=429)
            return post(url, **kwargs)

        session.post.side_effect = post_with_retry
        with (
            patch.object(
                handover_spx, "load_config", return_value={"cookie": "x=y", "headers": {}}
            ),
            patch.object(handover_spx.time, "sleep"),
        ):
            statuses = handover_spx.query("root", codes, session=session)
            self.assertEqual(len(statuses), 60)
            self.assertTrue(all(v["state"] == "returned" for v in statuses.values()))
            self.assertEqual(session.post.call_count, 5)
            session.post.side_effect = None
            session.post.return_value = self._response(
                {
                    "retcode": 0,
                    "data": {
                        "page_no": 1,
                        "count": 50,
                        "total": 1,
                        "list": [{"shipment_id": "SPXVN999B", "order_flow": 2, "order_status": 6}],
                    },
                }
            )
            with self.assertRaises(spx_session.SpxError):
                handover_spx.query("root", [codes[0]], session=session)


class SessionTests(unittest.TestCase):
    def test_full_context_roundtrip_and_atomic_failed_update(self):
        config = {
            "cookie": "spx_uk=secret; spx_uid=1; csrftoken=csrf; ds=captured",
            "headers": {"1234abcd": "x" * 4000, "user-agent": "captured"},
        }
        values = {}

        def save(service, key, value):
            values[(service, key)] = value

        with (
            patch.object(
                spx_session.keyring, "get_password", side_effect=lambda s, k: values.get((s, k))
            ),
            patch.object(spx_session.keyring, "set_password", side_effect=save) as setter,
            patch.object(
                spx_session.keyring,
                "delete_password",
                side_effect=lambda s, k: values.pop((s, k), None),
            ),
        ):
            spx_session.save_config("root", config)
            self.assertEqual(spx_session.load_config("root"), config)
            original = dict(values)

            def fail_on_manifest(service, key, value):
                if value.startswith("{"):
                    raise RuntimeError("private credential failure")
                save(service, key, value)

            setter.side_effect = fail_on_manifest
            with self.assertRaises(spx_session.SpxError):
                spx_session.save_config("root", config)
            self.assertEqual(values, original)
            self.assertEqual(spx_session.load_config("root"), config)

    def test_invalid_header_and_backend_errors_do_not_leak(self):
        with self.assertRaises(spx_session.SpxError):
            spx_session.validate(
                {
                    "cookie": "spx_uk=x; spx_uid=1; csrftoken=y",
                    "headers": {"host": "another.example"},
                }
            )
        with patch.object(spx_session.keyring, "get_password", side_effect=RuntimeError("SECRET")):
            self.assertNotIn("SECRET", handover_spx.check_message("root", ["SPXVN01B"], []))


class MailIsolationTests(unittest.TestCase):
    def test_returned_extra_is_removed_from_mail_but_receipt_count_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            template = Mock()
            template.is_file.return_value = True
            template.read_bytes.return_value = b"template"
            with (
                patch.object(handover, "TEMPLATE", template),
                patch.object(handover, "read_mail", return_value=(["SPXVN01B"], [])),
                patch.object(
                    handover, "read_received", return_value=["SPXVN01B", "SPXVN02B", "SPXVN03B"]
                ),
                patch.object(handover, "fill_template", return_value=b"workbook") as fill,
                patch(
                    "dem_bot.handover_wms.check",
                    return_value={
                        "SPXVN02B": {"state": "arrived"},
                        "SPXVN03B": {"state": "arrived"},
                    },
                ),
                patch.object(
                    handover_spx,
                    "query",
                    return_value={
                        "SPXVN02B": {"state": "returned", "label": "Return SOC Returned"},
                        "SPXVN03B": {"state": "other", "label": "SPX status 7"},
                    },
                ),
            ):
                result = handover.run(Path(directory) / "data", date(2026, 11, 21))
            data = result["data"]
            self.assertEqual(data["extra"], ["SPXVN03B"])
            self.assertEqual(data["received_count"], 3)
            self.assertTrue(data["email_ready"])
            self.assertNotIn("SPXVN02B", data["email_body"])
            self.assertIn("SPXVN03B", data["email_body"])
            self.assertEqual(fill.call_args.kwargs["excluded_extra"], ["SPXVN02B"])
            self.assertIn("WH nhận dư: 2 đơn\nSPXVN02B\nSPXVN03B", result["seatalk_messages"][0])
            self.assertIn("SPXVN02B | Return SOC Returned", result["seatalk_messages"][1])

    def test_spx_success_or_failure_never_changes_mail_or_workbook(self):
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            template = Mock()
            template.is_file.return_value = True
            template.read_bytes.return_value = b"template"
            with (
                patch.object(handover, "TEMPLATE", template),
                patch.object(handover, "read_mail", return_value=(["SPXVN01B"], [])),
                patch.object(handover, "read_received", return_value=["SPXVN02B"]),
                patch.object(handover, "fill_template", return_value=b"unchanged workbook"),
                patch(
                    "dem_bot.handover_wms.check",
                    return_value={
                        "SPXVN01B": {"state": "not_arrived"},
                        "SPXVN02B": {"state": "arrived"},
                    },
                ),
                patch.object(
                    handover_spx,
                    "query",
                    side_effect=[
                        {"SPXVN01B": "returned", "SPXVN02B": "other"},
                        RuntimeError("SECRET"),
                    ],
                ),
                patch("dem_bot.handover_mail.prepare") as prepare,
            ):
                first = handover.run(data_dir, date(2026, 11, 20), owner="test")
                second = handover.run(data_dir, date(2026, 11, 20), owner="test")
            for result in (first, second):
                report = Path(result["data"]["report_path"])
                self.assertEqual(report.read_bytes(), b"unchanged workbook")
                self.assertNotIn(
                    "Return SOC Returned",
                    (report.parent / "email-body.txt").read_text(encoding="utf-8"),
                )
                self.assertNotIn("SECRET", str(result))
            self.assertEqual(first['data']['missing'], second['data']['missing'])
            self.assertEqual(first['data']['extra'], second['data']['extra'])
            self.assertIn('chưa xác minh', second['data']['email_body'])
            self.assertTrue(second['data']['email_ready'])
            self.assertEqual(first["data"]["missing"], second["data"]["missing"])
            self.assertEqual(first["data"]["extra"], second["data"]["extra"])
            summary = first["seatalk_messages"][0]
            self.assertIn("WH nhận thiếu: 1 đơn\nSPXVN01B\n", summary)
            self.assertIn("WH nhận dư: 1 đơn\nSPXVN02B\n", summary)
            self.assertIn("Return SOC Returned", first["seatalk_messages"][1])
            self.assertIn("Return SOC Returned", first["message"])
            self.assertIn("Chưa xác minh", second["seatalk_messages"][1])
            self.assertEqual(prepare.call_count, 2)


if __name__ == "__main__":
    unittest.main()
