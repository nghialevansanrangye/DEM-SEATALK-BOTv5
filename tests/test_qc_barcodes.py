import unittest
from unittest.mock import Mock
from dem_bot.ri_qc import sku_barcodes, resolved_barcodes


class QcBarcodeTests(unittest.TestCase):
    def test_missing_upc_does_not_query_catalog(self):
        api = Mock()
        self.assertEqual(resolved_barcodes(api, "12_34", {"upc_barcode3": ""}), [])
        api.open.assert_not_called()

    def test_existing_qc_upc_does_not_add_network_request(self):
        api = Mock()
        self.assertEqual(resolved_barcodes(api, "12_34", {"upc_barcode3": "00123"}), ["00123"])
        api.open.assert_not_called()

    def test_additional_explicit_upc_fields_from_reference_tool(self):
        self.assertEqual(
            sku_barcodes(
                {
                    "upc_barcode1": "00123",
                    "upc_barcode2": "00456",
                    "barcode_list": ["00789"],
                    "pms_barcode_list": ["00123", "ABC"],
                    "wms_upc": "XYZ",
                    "upc": 123456789012,
                }
            ),
            ["123456789012", "00123", "00456", "00789", "ABC", "XYZ"],
        )

    def test_missing_placeholders_and_booleans_are_not_scannable(self):
        self.assertEqual(
            sku_barcodes({"upc": True, "barcode_list": ["null", "None", "NaN", "", {}, 123]}),
            ["123"],
        )

    def test_does_not_guess_a_barcode_from_seller_or_combo_identity(self):
        self.assertEqual(
            sku_barcodes(
                {"seller_sku": "123", "item_id": 123, "actual_sku_id_and_qty_list": ["12_34(2)"]}
            ),
            [],
        )

    def test_string_list_and_duplicate_codes_preserve_leading_zeroes(self):
        self.assertEqual(
            sku_barcodes(
                {"upc_barcode3": ["001234567890", " AbC "]},
                {"upc_code_list": ["001234567890", "009876543210"]},
            ),
            ["001234567890", "ABC", "009876543210"],
        )

    def test_delimited_codes_are_individually_scannable(self):
        self.assertEqual(
            sku_barcodes({"upc_barcode3": "001,002;003\r\n004"}), ["001", "002", "003", "004"]
        )

    def test_explicit_alias_fields_and_pipe_delimiters(self):
        self.assertEqual(
            sku_barcodes(
                {
                    "ean": "6977396930331|8850029042237",
                    "barcodes": ["VNH0060173-0"],
                    "upc_codes": "LA-DGPB-71139-CHESTNUTBROWN-1PCS",
                    "gtin": "000123",
                }
            ),
            [
                "6977396930331",
                "8850029042237",
                "000123",
                "VNH0060173-0",
                "LA-DGPB-71139-CHESTNUTBROWN-1PCS",
            ],
        )

    def test_does_not_treat_other_sku_fields_or_objects_as_barcodes(self):
        self.assertEqual(sku_barcodes({"sku_id": "12_34", "upc_code_list": [None, {}, True]}), [])
