from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from scripts.setup_sheet import configure


class TwoWarehouseTests(unittest.TestCase):
    def test_setup_validates_both_sources_before_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            reader = Mock()
            configure(directory, True, ["VNDB", "VNDL"], reader)
            self.assertEqual([c.args[3] for c in reader.call_args_list], ["VNDB", "VNDL"])
            old = (Path(directory) / "bot.json").read_text()
            reader.side_effect = [None, ValueError("second source failed")]
            with self.assertRaises(ValueError):
                configure(directory, False, ["VNDB", "VNDL"], reader)
            self.assertEqual((Path(directory) / "bot.json").read_text(), old)
