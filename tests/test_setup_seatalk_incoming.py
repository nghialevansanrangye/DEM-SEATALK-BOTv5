"""Incoming setup activates only an explicit valid portal URL and destination."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import setup_seatalk_incoming as setup


class IncomingSetupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_explicit_url_saved_without_secret_or_network_attempt(self):
        url = "wss://events.example.com/ws/bot"
        validator = Mock(return_value=url)
        with patch.object(setup.seatalk, "load_config", return_value={"app_id": "app"}):
            config = setup.configure(self.root, url, validator)
        validator.assert_called_once_with(url)
        self.assertEqual(config, {"enabled": True, "transport": "websocket", "url": url})
        self.assertEqual(json.loads((self.root / "seatalk-incoming.json").read_text()), config)
        self.assertNotIn("app_secret", config)
        self.assertNotIn("token", config)

    def test_enter_uses_sdk_default_without_reentering_credentials(self):
        endpoint = "wss://ws-openapi.haiserve.com/ws/bot"
        with (
            patch.object(setup, "ROOT", self.root),
            patch.object(setup, "default_websocket_url", return_value=endpoint),
            patch.object(setup, "configure") as configure,
            patch("builtins.input", return_value=""),
            patch.object(setup.sys, "argv", ["setup_seatalk_incoming.py"]),
        ):
            self.assertEqual(setup.main(), 0)
        configure.assert_called_once_with(self.root / "data", endpoint)

    def test_bad_url_preserves_previous_config_and_does_not_read_destination(self):
        path = self.root / "seatalk-incoming.json"
        path.write_text('{"enabled":false}')
        with patch.object(setup.seatalk, "load_config") as load:
            with self.assertRaises(ValueError):
                setup.configure(self.root, "http://bad", Mock(side_effect=ValueError("bad URL")))
        load.assert_not_called()
        self.assertEqual(path.read_text(), '{"enabled":false}')

    def test_no_destination_does_not_activate_receiver(self):
        with patch.object(setup.seatalk, "load_config", return_value=None):
            with self.assertRaises(ValueError):
                setup.configure(self.root, "wss://events.example.com/ws", lambda value: value)
        self.assertFalse((self.root / "seatalk-incoming.json").exists())


if __name__ == "__main__":
    unittest.main()
