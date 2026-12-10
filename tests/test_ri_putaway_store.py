"""Offline contracts for basket reuse and transactional source claims."""

from contextlib import closing
import sqlite3
import unittest

from dem_bot import ri_putaway_store as store


def record(key="ASN1", workbook="book", sku="1_2", signature="fingerprint"):
    return dict(source_key=key, workbook_id=workbook, sku=sku, fingerprint=signature)


class SourceAssignmentTests(unittest.TestCase):
    def test_completed_allocation_recovery_requires_receipt_and_source_proof(self):
        old, new = record(), record("ASN2")
        resolved = {"ASN1": ("LOC-A", 2), "ASN2": ("LOC-B", 3)}
        with closing(sqlite3.connect(":memory:")) as cx:
            store.initialize(cx)
            with cx:
                store.claim_records(cx, "book", "VNDB", "PA1", [old, new], resolved=resolved)
            actual = store.reconcile_allocations(
                cx,
                "book",
                "VNDB",
                "PA1",
                "1_2",
                [new],
                {"LOC-B": 3},
                {"ASN2": ("LOC-B", 3)},
                [("LOC-A", 2, "accepted")],
            )
            self.assertEqual(actual, {"LOC-A": 2, "LOC-B": 3})
            for task, qty, state in (
                ("PA2", 2, "accepted"),
                ("PA1", 1, "accepted"),
                ("PA1", 2, "uncertain"),
            ):
                with (
                    self.subTest(task=task, qty=qty, state=state),
                    self.assertRaises(store.SourceAssignmentError),
                ):
                    store.reconcile_allocations(
                        cx,
                        "book",
                        "VNDB",
                        task,
                        "1_2",
                        [new],
                        {"LOC-B": 3},
                        {"ASN2": ("LOC-B", 3)},
                        [("LOC-A", qty, state)],
                    )

    def test_changed_source_allocation_rolls_back_and_legacy_is_not_invented(self):
        with closing(sqlite3.connect(":memory:")) as cx:
            store.initialize(cx)
            with cx:
                store.claim_records(
                    cx, "book", "VNDB", "PA1", [record()], resolved={"ASN1": ("LOC-A", 2)}
                )
            with self.assertRaises(store.SourceAssignmentError), cx:
                store.claim_records(
                    cx, "book", "VNDB", "PA1", [record()], resolved={"ASN1": ("LOC-B", 2)}
                )
            self.assertEqual(
                cx.execute("SELECT location,qty FROM source_allocations").fetchall(), [("LOC-A", 2)]
            )
            with self.assertRaises(store.SourceAssignmentError):
                store.reconcile_allocations(
                    cx, "book", "VNDB", "legacy", "1_2", [], {}, {}, [("LOC-A", 2, "accepted")]
                )

    def test_same_task_keeps_records_and_new_task_excludes_only_claimed_sources(self):
        old, new = record(), record("ASN2")
        with closing(sqlite3.connect(":memory:")) as cx:
            store.initialize(cx)
            with cx:
                store.claim_records(cx, "book", "VNDB", "PA1", [old])
            self.assertEqual(store.available_records(cx, "book", "VNDB", "PA1", [old]), ([old], 0))
            self.assertEqual(
                store.available_records(cx, "book", "VNDB", "PA2", [old, new]), ([new], 1)
            )
            with self.assertRaises(store.SourceAssignmentError):
                with cx:
                    store.claim_records(cx, "book", "VNDB", "PA2", [old])

    def test_workbook_and_warehouse_namespaces_remain_independent(self):
        with closing(sqlite3.connect(":memory:")) as cx:
            store.initialize(cx)
            with cx:
                store.claim_records(cx, "book", "VNDB", "PA1", [record()])
            other_book = record(workbook="other")
            self.assertEqual(
                store.available_records(cx, "other", "VNDB", "PA2", [other_book]), ([other_book], 0)
            )
            self.assertEqual(
                store.available_records(cx, "book", "VNDL", "PA2", [record()]), ([record()], 0)
            )
            with self.assertRaises(store.SourceAssignmentError):
                store.available_records(cx, "other", "VNDB", "PA2", [record()])

    def test_changed_or_duplicate_source_is_not_silently_assigned(self):
        with closing(sqlite3.connect(":memory:")) as cx:
            store.initialize(cx)
            with cx:
                store.claim_records(cx, "book", "VNDB", "PA1", [record()])
            for records in ([record(signature="changed")], [record(), record()], [{"sku": "1_2"}]):
                with self.subTest(records=records), self.assertRaises(store.SourceAssignmentError):
                    store.available_records(cx, "book", "VNDB", "PA1", records)

    def test_failed_local_transaction_rolls_back_source_and_submit_together(self):
        with closing(sqlite3.connect(":memory:")) as cx:
            store.initialize(cx)
            cx.execute("CREATE TABLE submits (task TEXT PRIMARY KEY)")
            with self.assertRaises(RuntimeError):
                with cx:
                    store.claim_records(cx, "book", "VNDB", "PA1", [record()])
                    cx.execute("INSERT INTO submits VALUES(?)", ("PA1",))
                    raise RuntimeError("abort before WMS request")
            self.assertEqual(cx.execute("SELECT * FROM source_assignments").fetchall(), [])
            self.assertEqual(cx.execute("SELECT * FROM submits").fetchall(), [])

    def test_legacy_submit_receipts_do_not_invent_source_assignments(self):
        with closing(sqlite3.connect(":memory:")) as cx:
            cx.execute("CREATE TABLE submits (task TEXT, sku TEXT, qty INTEGER)")
            cx.execute("INSERT INTO submits VALUES(?,?,?)", ("PA1", "1_2", 1))
            store.initialize(cx)
            self.assertEqual(
                store.available_records(cx, "book", "VNDB", "PA2", [record()]), ([record()], 0)
            )
