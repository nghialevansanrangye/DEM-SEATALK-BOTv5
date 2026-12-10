import json
import unittest
from datetime import date
from unittest.mock import Mock
from dem_bot import handover_wms as w
from dem_bot.report_protocol import validate_request


class ArrivalTests(unittest.TestCase):
    def test_matching_record_with_zero_total_is_not_discarded(self):
        transport = Mock()
        transport.ri_report.return_value = {
            "status": 200,
            "body": json.dumps(
                {
                    "retcode": 0,
                    "data": {
                        "total": 0,
                        "list": [
                            {
                                "return_tn": "SPXVN01B",
                                "real_arrival_time": 1795140534,
                                "buyer_name": "private",
                                "task_status": 3,
                            }
                        ],
                    },
                }
            ),
        }
        records = w.query(transport, "SPXVN01B")
        self.assertEqual(records[0]["arrival_local"], "20/11/2026 09:08:54")
        self.assertNotIn("buyer_name", records[0])

    def test_conflicting_empty_response_is_unknown(self):
        transport = Mock()
        transport.ri_report.return_value = {
            "status": 200,
            "body": json.dumps({"retcode": 0, "data": {"total": 1, "list": []}}),
        }
        with self.assertRaises(ValueError):
            w.query(transport, "SPXVN01B")

    def test_arrived_missing_added_but_extra_not_duplicated(self):
        result = w.reconcile(
            ["A", "B", "D"],
            ["B", "C"],
            {"A": {"state": "arrived"}, "C": {"state": "arrived"}, "D": {"state": "not_arrived"}},
        )
        self.assertEqual(result["received"], ["A", "B", "C"])
        self.assertEqual(result["missing"], ["D"])
        self.assertEqual(result["extra"], ["C"])
        self.assertEqual(result["added_from_wms"], ["A"])
        self.assertEqual(result["unknown"], [])

    def test_unknown_never_added(self):
        result = w.reconcile(["A"], [], {"A": {"state": "unknown"}})
        self.assertEqual(result["received"], [])
        self.assertEqual(result["unknown"], ["A"])

    def test_exact_tracking_match(self):
        self.assertEqual(
            w.inspect_rows([{"return_tn": "SPXVN02B", "real_arrival_time": 123}], "SPXVN01B"), []
        )

    def test_email_matches_template(self):
        body = w.email_body(date(2026, 11, 20), 574, 572, ["A", "B"], [])
        self.assertIn("572/574", body)
        self.assertIn("20.11.2026", body)
        self.assertIn("bàn giao: 2\nA\nB", body)
        self.assertIn("bàn giao: 0", body)

    def test_bounded_search_operation(self):
        args = {
            "operation": "search_asn",
            "site": "VNDL",
            "identity": "a" * 64,
            "tracking": "SPXVN01B",
            "page": 1,
        }
        self.assertEqual(validate_request(args), args)
        with self.assertRaises(ValueError):
            validate_request(dict(args, tracking="bad"))


if __name__ == "__main__":
    unittest.main()
