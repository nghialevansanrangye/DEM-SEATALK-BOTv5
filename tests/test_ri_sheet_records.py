import unittest
import unicodedata

from dem_bot.ri_filter import RiFilterError
from dem_bot.ri_sheet_records import fingerprint, matching_sheet_rows, plan_import, source_key

SOURCE = [
    "Return ASN",
    "SKU",
    "Sku Quality",
    "Box ID",
    "Batch No",
    "UID",
    "Received Qty",
    "Received Time",
    "Done Time",
    "Location",
    "WHS ID",
]
RECORD = [
    "ASN0001",
    "123_456",
    "Damage",
    "RIB00122",
    "",
    "",
    1,
    "12/03/2026 09:00:00",
    "",
    "",
    "VNDL",
]
TARGET = [
    "LM Tracking Number",
    "Sku",
    "WMS Qty",
    "Actual Qty",
    "SN/ORDER",
    "Issue",
    "Remark",
    "Damage ratio",
    "Value left (%)",
    "Retail Model",
    "Detail reasons",
    "Date",
    "Location_id",
    "=ARRAYFORMULA(...)",
]
MAPPED = [
    "SPXVN0001A",
    "123_456",
    1,
    1,
    "SN0001",
    "BỂ NẮP 25%",
    "BỂ NẮP 25%",
    0.25,
    0.75,
    "Consignment",
    "Physical Damage",
    46359,
    "VNDL-DBC-01-01-12-01",
    "",
]


class SourceKeyTests(unittest.TestCase):
    def test_reexport_keeps_identity_after_quantity_date_and_location_change(self):
        changed = list(RECORD)
        changed[6:10] = [2, "12/03/2026 10:00:00", "12/03/2026 11:00:00", "VNDL-DBC-01-01-12-01"]
        self.assertEqual(source_key(SOURCE, RECORD, "VNDL"), source_key(SOURCE, changed, "VNDL"))

    def test_reused_box_and_sku_with_new_asn_has_new_identity(self):
        changed = list(RECORD)
        changed[0] = "ASN0002"
        self.assertNotEqual(source_key(SOURCE, RECORD, "VNDL"), source_key(SOURCE, changed, "VNDL"))

    def test_all_source_dimensions_distinguish_records(self):
        for index, value in enumerate(
            ["ASN0002", "999_888", "Good", "RIB00123", "BATCH002", "UID002"]
        ):
            changed = list(RECORD)
            changed[index] = value
            with self.subTest(index=index):
                self.assertNotEqual(
                    source_key(SOURCE, RECORD, "VNDL"), source_key(SOURCE, changed, "VNDL")
                )

    def test_site_namespacing_prevents_cross_warehouse_matches(self):
        without_warehouse = SOURCE[:-1]
        self.assertNotEqual(
            source_key(without_warehouse, RECORD[:-1], "VNDL"),
            source_key(without_warehouse, RECORD[:-1], "VNDB"),
        )

    def test_reordered_headers_and_normalized_identifiers_match(self):
        headers = [h.lower().replace(" ", "  ") for h in reversed(SOURCE)]
        row = list(reversed(RECORD))
        row[headers.index("return  asn")] = " asn0001 "
        row[headers.index("sku  quality")] = " damage "
        row[headers.index("box  id")] = " rib00122 "
        self.assertEqual(source_key(headers, row, "vndl"), source_key(SOURCE, RECORD, "VNDL"))

    def test_required_identity_must_be_present(self):
        for field in ("Return ASN", "SKU", "Sku Quality"):
            index = SOURCE.index(field)
            changed = list(RECORD)
            changed[index] = None
            with self.subTest(field=field):
                self.assertIsNone(source_key(SOURCE, changed, "VNDL"))
                self.assertIsNone(
                    source_key(
                        SOURCE[:index] + SOURCE[index + 1 :],
                        RECORD[:index] + RECORD[index + 1 :],
                        "VNDL",
                    )
                )

    def test_missing_optional_box_batch_uid_is_explicitly_supported(self):
        self.assertIsNotNone(source_key(SOURCE[:3], RECORD[:3], "VNDL"))

    def test_wrong_site_or_duplicate_identity_header_is_rejected(self):
        for headers, row, site in (
            (SOURCE, RECORD, "VNDB"),
            (SOURCE, RECORD, "INVALID"),
            (SOURCE + ["sku"], RECORD + ["999"], "VNDL"),
        ):
            with self.subTest(site=site, headers=headers), self.assertRaises(RiFilterError):
                source_key(headers, row, site)


class FingerprintTests(unittest.TestCase):
    def test_manual_actual_qty_import_date_destination_and_formula_are_excluded(self):
        changed = list(MAPPED)
        for index, value in (
            (3, 99),
            (11, 46360),
            (12, "VNDL-IMBC-01-01-12-01"),
            (13, "=SUM(A2:A5)"),
        ):
            changed[index] = value
        self.assertEqual(fingerprint(TARGET, MAPPED), fingerprint(TARGET, changed))

    def test_same_sku_different_order_or_quantity_does_not_match(self):
        for index, value in (
            (0, "SPXVN0002A"),
            (1, "999_888"),
            (2, 2),
            (4, "SN0002"),
            (5, "MẤT XÁC 0%"),
            (6, "KHÁC"),
            (7, 0.5),
            (8, 0.5),
            (9, "Outright"),
            (10, "Other"),
        ):
            changed = list(MAPPED)
            changed[index] = value
            with self.subTest(index=index):
                self.assertNotEqual(fingerprint(TARGET, MAPPED), fingerprint(TARGET, changed))

    def test_numeric_representation_unicode_and_whitespace_are_canonical(self):
        changed = list(MAPPED)
        changed[0] = " spxvn0001a "
        changed[2] = "1.000"
        changed[5] = unicodedata.normalize("NFD", " BỂ  NẮP 25% ")
        changed[7:9] = ["25%", "0.75000"]
        self.assertEqual(fingerprint(TARGET, MAPPED), fingerprint(TARGET, changed))

    def test_header_order_and_case_do_not_change_fingerprint(self):
        self.assertEqual(
            fingerprint(TARGET, MAPPED),
            fingerprint([h.lower() for h in reversed(TARGET)], list(reversed(MAPPED))),
        )

    def test_missing_awb_or_sku_does_not_generate_weak_fingerprint(self):
        for index in (0, 1):
            changed = list(MAPPED)
            changed[index] = ""
            self.assertIsNone(fingerprint(TARGET, changed))
        self.assertIsNone(fingerprint(["Sku", "WMS Qty"], ["123_456", 1]))

    def test_blank_numeric_is_missing_not_zero(self):
        headers = ["LM Tracking Number", "Sku", "WMS Qty"]
        self.assertEqual(
            fingerprint(headers, ["A", "1", None]), fingerprint(headers, ["A", "1", "  "])
        )
        self.assertNotEqual(
            fingerprint(headers, ["A", "1", ""]), fingerprint(headers, ["A", "1", 0])
        )
        self.assertEqual(fingerprint(headers, ["A", "1"]), fingerprint(headers, ["A", "1", None]))

    def test_invalid_nonfinite_or_negative_quantity_is_rejected(self):
        for value in ("bad", "NaN", "Infinity", float("nan"), True, -1, "=SUM(A1:A2)"):
            changed = list(MAPPED)
            changed[2] = value
            with self.subTest(value=value), self.assertRaises(RiFilterError):
                fingerprint(TARGET, changed)

    def test_percentage_outside_fraction_range_is_rejected(self):
        for value in ("101%", -0.1, 25, "NaN", True):
            changed = list(MAPPED)
            changed[7] = value
            with self.subTest(value=value), self.assertRaises(RiFilterError):
                fingerprint(TARGET, changed)

    def test_duplicate_business_header_is_rejected_but_duplicate_dates_allowed(self):
        with self.assertRaises(RiFilterError):
            fingerprint(TARGET + ["sku"], MAPPED + ["123_456"])
        self.assertEqual(
            fingerprint(TARGET, MAPPED), fingerprint(TARGET + ["Date"], MAPPED + [999])
        )


class MatchingRowsTests(unittest.TestCase):
    def test_returns_all_one_based_sheet_rows_without_collapsing_ambiguity(self):
        other = list(MAPPED)
        other[0] = "SPXVNOTHER"
        values = [TARGET, MAPPED, [], other, MAPPED]
        self.assertEqual(matching_sheet_rows(TARGET, values, MAPPED), [2, 5])

    def test_missing_identifiers_and_unrelated_rows_do_not_match(self):
        self.assertEqual(matching_sheet_rows(TARGET, [TARGET, []], MAPPED), [])
        self.assertEqual(matching_sheet_rows(TARGET, [TARGET, MAPPED], []), [])

    def test_zero_quantity_and_identifier_leading_zeros_are_preserved(self):
        headers = ["LM Tracking Number", "Sku", "WMS Qty"]
        row = ["00001", "001_002", 0]
        self.assertEqual(
            matching_sheet_rows(headers, [headers, row], ["00001", "001_002", "0.0"]), [2]
        )
        self.assertEqual(matching_sheet_rows(headers, [headers, row], ["1", "001_002", 0]), [])


class ImportPlanTests(unittest.TestCase):
    def test_mismatched_source_and_mapped_counts_are_rejected(self):
        for source_rows, mapped in (
            ([RECORD], []),
            ([], [MAPPED]),
            ([RECORD, RECORD], [MAPPED]),
            ([RECORD], [MAPPED, MAPPED]),
        ):
            with self.subTest(source_count=len(source_rows), mapped_count=len(mapped)):
                with self.assertRaisesRegex(RiFilterError, "Số dòng"):
                    plan_import(
                        SOURCE, source_rows, TARGET, mapped, "VNDL", "Damage", [TARGET], 1, {}
                    )

    def test_iterable_inputs_also_reject_mismatched_counts(self):
        with self.assertRaisesRegex(RiFilterError, "Số dòng"):
            plan_import(SOURCE, iter([RECORD]), TARGET, iter([]), "VNDL", "Damage", [TARGET], 1, {})

    def test_different_sources_cannot_claim_same_fingerprint_in_one_batch(self):
        other = list(RECORD)
        other[0] = "ASN0002"
        for sheet_rows in ([TARGET], [TARGET, MAPPED]):
            with self.subTest(existing=bool(sheet_rows[1:])):
                with self.assertRaisesRegex(RiFilterError, "Hai bản ghi RI"):
                    plan_import(
                        SOURCE,
                        [RECORD, other],
                        TARGET,
                        [MAPPED, MAPPED],
                        "VNDL",
                        "Damage",
                        sheet_rows,
                        len(sheet_rows),
                        {},
                    )

    def test_existing_ledger_claim_rejects_different_source_without_mutating_ledger(self):
        other = list(RECORD)
        other[0] = "ASN0002"
        owner = source_key(SOURCE, other, "VNDL")
        known = {owner: dict(fingerprint=fingerprint(TARGET, MAPPED), title="Damage", row=2)}
        expected = {key: dict(value) for key, value in known.items()}
        for sheet_rows in ([TARGET], [TARGET, MAPPED]):
            with self.subTest(existing=bool(sheet_rows[1:])):
                with self.assertRaisesRegex(RiFilterError, "Hai bản ghi RI"):
                    plan_import(
                        SOURCE,
                        [RECORD],
                        TARGET,
                        [MAPPED],
                        "VNDL",
                        "Damage",
                        sheet_rows,
                        len(sheet_rows),
                        known,
                    )
                self.assertEqual(known, expected)

    def test_same_source_reuses_existing_sheet_row(self):
        key = source_key(SOURCE, RECORD, "VNDL")
        record = dict(
            source_key=key, fingerprint=fingerprint(TARGET, MAPPED), title="Damage", row=2
        )
        known = {key: dict(record)}
        planned = plan_import(
            SOURCE, [RECORD], TARGET, [MAPPED], "VNDL", "Damage", [TARGET, MAPPED], 2, known
        )
        self.assertEqual(planned, [(RECORD, MAPPED, record, False)])
        self.assertEqual(known, {key: record})

    def test_distinct_fingerprints_append_consecutive_rows(self):
        other_source = list(RECORD)
        other_source[0] = "ASN0002"
        other_target = list(MAPPED)
        other_target[0] = "SPXVN0002A"
        known = {}
        planned = plan_import(
            SOURCE,
            [RECORD, other_source],
            TARGET,
            [MAPPED, other_target],
            "VNDL",
            "Damage",
            [TARGET],
            4,
            known,
        )
        self.assertEqual([record["row"] for _, _, record, _ in planned], [5, 6])
        self.assertEqual([append for _, _, _, append in planned], [True, True])
        self.assertEqual(known, {})

    def test_identical_fingerprint_claim_in_another_tab_does_not_conflict(self):
        known = {
            "other-source": dict(fingerprint=fingerprint(TARGET, MAPPED), title="Other tab", row=2)
        }
        planned = plan_import(
            SOURCE, [RECORD], TARGET, [MAPPED], "VNDL", "Damage", [TARGET, MAPPED], 2, known
        )
        self.assertEqual(planned[0][2]["row"], 2)
        self.assertFalse(planned[0][3])
