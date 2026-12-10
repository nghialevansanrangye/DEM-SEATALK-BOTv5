"""Setup commits a new notification destination only after its test succeeds."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import setup_seatalk
from dem_bot import seatalk


class SetupSeaTalkTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.vault = Mock()

    def test_group_test_saves_exact_destination_without_private_lookup_or_secret_file(self):
        group = "MDgxODczMDA3OTMy"
        with patch.object(setup_seatalk.seatalk, "Client") as client:
            config = setup_seatalk.configure(
                self.directory, "group", "app-1", "fake-secret", group, True, self.vault
            )
        instance = client.return_value
        instance.lookup_employee.assert_not_called()
        instance.send_text.assert_not_called()
        instance.send_group_text.assert_called_once()
        self.assertEqual(instance.send_group_text.call_args.args[0], group)
        self.assertTrue(config["enabled"])
        self.assertEqual(config["mode"], "group")
        self.assertNotIn("employee_code", config)
        saved = (self.directory / "seatalk.json").read_text()
        self.assertNotIn("fake-secret", saved)
        self.vault.set_password.assert_called_once_with(seatalk.SERVICE, "app-1", "fake-secret")

    def test_failed_group_test_preserves_existing_personal_configuration(self):
        previous = {
            "enabled": True,
            "mode": "single",
            "app_id": "app-old",
            "employee_code": "person-1",
        }
        path = self.directory / "seatalk.json"
        path.write_text(json.dumps(previous))
        with patch.object(setup_seatalk.seatalk, "Client") as client:
            instance = client.return_value
            instance.send_group_text.side_effect = seatalk.SeaTalkError("Group rejected")
            with self.assertRaises(seatalk.SeaTalkError):
                setup_seatalk.configure(
                    self.directory, "group", "app-new", "fake-secret", "group-1", True, self.vault
                )
        self.assertEqual(json.loads(path.read_text()), previous)
        self.vault.set_password.assert_not_called()
        instance.send_group_text.assert_called_once()
        instance.send_text.assert_not_called()
        instance.lookup_employee.assert_not_called()

    def test_personal_setup_remains_isolated_from_group_mode(self):
        with patch.object(setup_seatalk.seatalk, "Client") as client:
            client.return_value.lookup_employee.return_value = "person-1"
            config = setup_seatalk.configure(
                self.directory,
                "single",
                "app-1",
                "fake-secret",
                "person@example.com",
                True,
                self.vault,
            )
        client.return_value.lookup_employee.assert_called_once_with("person@example.com")
        client.return_value.send_text.assert_called_once()
        client.return_value.send_group_text.assert_not_called()
        self.assertEqual(config["employee_code"], "person-1")
        self.assertNotIn("group_id", config)


if __name__ == "__main__":
    unittest.main()
