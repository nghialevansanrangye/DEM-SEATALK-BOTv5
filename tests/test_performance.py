import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from dem_bot.performance import measure


class PerformanceTests(unittest.TestCase):
    def test_success_and_failure_record_no_exception_details(self):
        with tempfile.TemporaryDirectory() as folder:
            with measure(folder, "handover.gmail"):
                pass
            with self.assertRaisesRegex(ValueError, "PRIVATE"):
                with measure(folder, "handover.spx"):
                    raise ValueError("PRIVATE")
            text = (Path(folder) / "performance.jsonl").read_text()
            rows = [json.loads(line) for line in text.splitlines()]
            self.assertEqual([row["ok"] for row in rows], [True, False])
            self.assertTrue(all(row["seconds"] >= 0 for row in rows))
            self.assertNotIn("PRIVATE", text)

    def test_metrics_failure_does_not_change_outcome(self):
        with patch("dem_bot.performance.peak_memory_bytes", side_effect=RuntimeError):
            with measure("unused", "handover.wms"):
                pass
