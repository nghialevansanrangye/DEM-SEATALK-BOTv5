"""Offline contracts shared by RI and Onhand export recovery."""

import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError

from dem_bot.report_jobs import CandidateTracker, ExportJournal, AmbiguousExport


class ExportJournalTests(unittest.TestCase):
    def test_rejected_create_allows_new_attempt_but_timeout_remains_pending(self):
        for failure, phase in (
            (HTTPError("https://example.invalid", 403, "", {}, None), "rejected"),
            (TimeoutError(), "uncertain"),
        ):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory:
                journal = ExportJournal(Path(directory) / "pending.json")

                def create():
                    raise failure

                with self.assertRaises(type(failure)):
                    journal.create({"site": "VNDL"}, create)
                self.assertEqual(json.loads(journal.path.read_text())["phase"], phase)
                self.assertEqual(journal.resume() is None, phase == "rejected")

    def test_failed_post_without_response_does_not_lose_recovery_state(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = ExportJournal(Path(directory) / "pending.json")
            journal.save({"site": "VNDB", "phase": "uncertain"})
            self.assertEqual(journal.resume()["site"], "VNDB")


class CandidateTests(unittest.TestCase):
    def test_without_id_waits_for_second_observation_and_detects_later_competitor(self):
        tracker = CandidateTracker()
        ready = {"RC1": {"task_id": "RC1", "task_status": 2, "processed_percentage": 100}}
        self.assertIsNone(tracker.observe(ready))
        with self.assertRaises(AmbiguousExport):
            tracker.observe({**ready, "RC2": {"task_id": "RC2"}})

    def test_competitor_is_remembered_even_when_first_row_disappears(self):
        tracker = CandidateTracker()
        tracker.observe({"RC1": {"task_id": "RC1"}})
        with self.assertRaises(AmbiguousExport):
            tracker.observe({"RC2": {"task_id": "RC2"}})

    def test_confirmed_response_id_filters_unrelated_exports(self):
        tracker = CandidateTracker(expected_id="RC2")
        ready = {
            "RC1": {"task_id": "RC1"},
            "RC2": {"task_id": "RC2", "task_status": 2, "processed_percentage": 100},
        }
        self.assertEqual(tracker.observe(ready)["task_id"], "RC2")
