import os
from pathlib import Path
import tempfile
import unittest
from dem_bot.remembered_wms import SessionStore


@unittest.skipUnless(os.name == "nt", "Windows DPAPI")
class RememberedWmsTests(unittest.TestCase):
    def test_encrypted_roundtrip_update_and_logout(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SessionStore(directory)
            self.assertIsNone(store.load())
            state = {"cookie": "private-test-cookie"}
            store.save(state)
            self.assertNotIn(b"private-test-cookie", store.path.read_bytes())
            self.assertEqual(store.load(), state)
            store.save({"cookie": "renewed"})
            self.assertEqual(store.load(), {"cookie": "renewed"})
            self.assertEqual(len(list(Path(directory).iterdir())), 1)
            store.clear()
            self.assertIsNone(store.load())
            store.clear()

    def test_damaged_file_is_not_used(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SessionStore(directory)
            store.path.write_bytes(b"broken")
            self.assertIsNone(store.load())
