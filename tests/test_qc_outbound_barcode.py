import unittest
from unittest.mock import patch

from dem_bot import ri_qc
from dem_bot.commands import CommandError


class OutboundBarcodeTests(unittest.TestCase):
    def flow(self):
        flow = object.__new__(ri_qc.Flow)
        flow.draft = {"site": "VNDL", "orders": {"SPX1": {
            "task": "QCVNDL1", "asn": "RIVNDL1", "skus": {"1_2": {"barcodes": ["001234"]}}
        }}}
        flow.save = lambda: None
        return flow

    def test_return_hit_never_queries_outbound(self):
        with patch.object(ri_qc, "outbound_barcode_matches") as outbound:
            result = self.flow().resolve_barcode(object(), "SPX1", "001234")
        self.assertEqual(result["sku"], "1_2")
        outbound.assert_not_called()

    def test_return_miss_uses_outbound_and_caches_only_alias(self):
        flow = self.flow()
        with patch.object(ri_qc, "call", return_value={"list": []}), patch.object(
            ri_qc, "outbound_barcode_matches", return_value=["1_2"]
        ) as outbound:
            result = flow.resolve_barcode(object(), "SPX1", "NEWUPC")
        self.assertEqual(result["sku"], "1_2")
        outbound.assert_called_once()
        self.assertIn("NEWUPC", flow.draft["orders"]["SPX1"]["skus"]["1_2"]["barcodes"])

    def test_optional_outbound_failure_keeps_return_usable(self):
        flow = self.flow()
        with patch.object(ri_qc, "call", return_value={"list": []}), patch.object(
            ri_qc, "outbound_barcode_matches", side_effect=CommandError("lookup", "403")
        ):
            result = flow.resolve_barcode(object(), "SPX1", "NEWUPC")
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(flow.draft["orders"]["SPX1"]["skus"]["1_2"]["barcodes"], ["001234"])
        self.assertEqual(flow.resolve_barcode(object(), "SPX1", "1_2")["status"], "matched")

    def resolve(self, tracking="SPX1", sku="1_2", codes=None):
        responses = [
            {"list": [{"order_number": "OBVNDL123", "lm_tracking_number": tracking}], "total": 1},
            {"list": [{"sku_id": sku, "upc_list": codes or ["001234"]}], "total": 1},
        ]
        with patch.object(ri_qc, "call", side_effect=responses) as request:
            result = ri_qc.outbound_barcode_matches(
                object(), "SPX1", "001234", {"skus": {"1_2": {}}}, "VNDL"
            )
            return result, request

    def test_exact_upc_preserves_zeroes(self):
        result, request = self.resolve()
        self.assertEqual(result, ["1_2"])
        self.assertEqual(request.call_args_list[0].kwargs["body"]["second_search_key"], "SPX1,")
        self.assertEqual(request.call_args_list[1].kwargs["params"], {"order_number": "OBVNDL123"})

    def test_wrong_tracking_does_not_fetch_skus(self):
        result, request = self.resolve(tracking="OTHER")
        self.assertEqual(result, [])
        self.assertEqual(request.call_count, 1)

    def test_sku_outside_qc_is_rejected(self):
        with self.assertRaises(CommandError):
            self.resolve(sku="9_9")

    def test_sku_placeholder_is_not_real_upc(self):
        result, _ = self.resolve(codes=["1_2"])
        self.assertEqual(result, [])

    def test_incomplete_search_is_rejected(self):
        with patch.object(ri_qc, "call", return_value={"list": [], "total": 2}):
            with self.assertRaises(CommandError):
                ri_qc.outbound_barcode_matches(object(), "SPX1", "001234", {"skus": {}}, "VNDL")
