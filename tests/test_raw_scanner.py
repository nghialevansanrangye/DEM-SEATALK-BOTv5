import os
import unittest
from unittest.mock import patch

from dem_bot.raw_scanner import DIGITS, LETTERS, FrameDecoder, RawScanner, ScannerSession

KEYS = {v: k for k, v in {**LETTERS, **DIGITS}.items()}
OWNER = "a" * 32


def scan(session, code, device="scanner", foreground=True):
    for char in code:
        if char == "_":
            session.feed(device, 42, 0, foreground=foreground)
        make = 12 if char in "_-" else KEYS[char]
        session.feed(device, make, 0, foreground=foreground)
        session.feed(device, make, 1, foreground=foreground)
        if char == "_":
            session.feed(device, 42, 1, foreground=foreground)
    session.feed(device, 28, 0, foreground=foreground)


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        self.session = ScannerSession(lambda: self.now)

    def request(self, action="poll", **kwargs):
        return self.session.request(
            action, {"owner": OWNER, "target": "qCode", "epoch": "1", **kwargs}
        )

    def pair(self):
        self.request("start")
        scan(self.session, "SPX123")
        scan(self.session, "SPX123")
        self.request("confirm")
        self.request()

    def test_learning_does_not_dispatch(self):
        self.request("start")
        scan(self.session, "SPX123")
        state = self.request()
        self.assertEqual(state["candidate"], {"code": "SPX123", "count": 1})
        self.assertEqual(state["events"], [])
        with self.assertRaises(ValueError):
            self.request("confirm")

    def test_pair_requires_same_device_and_code(self):
        self.request("start")
        scan(self.session, "SPX123")
        scan(self.session, "SPX123", "keyboard")
        self.assertEqual(self.request()["candidate"]["count"], 1)
        scan(self.session, "SPX456", "keyboard")
        self.assertEqual(self.request()["candidate"]["count"], 1)

    def test_full_sku_preserves_initial_digit_and_underscore(self):
        self.pair()
        scan(self.session, "24797375740_259000056706")
        event = self.request()["events"][0]
        self.assertEqual(event["code"], "24797375740_259000056706")
        self.assertEqual(event["target"], "qCode")

    def test_other_keyboard_ignored_after_pairing(self):
        self.pair()
        scan(self.session, "SPX456", "keyboard")
        self.assertFalse(self.request()["events"])

    def test_foreground_other_app_discarded(self):
        self.pair()
        scan(self.session, "SPX456", foreground=False)
        self.assertFalse(self.request()["events"])

    def test_no_focus_discarded(self):
        self.pair()
        self.request(target="")
        scan(self.session, "SPX456")
        self.assertFalse(self.request()["events"])

    def test_lease_expiry_discards_partial(self):
        self.pair()
        self.session.feed("scanner", KEYS["A"], 0, foreground=True)
        self.now += 2
        self.request()
        scan(self.session, "SPX456")
        self.assertEqual(self.request()["events"][0]["code"], "SPX456")

    def test_duplicate_http_delivery_until_ack(self):
        self.pair()
        scan(self.session, "SPX456")
        first = self.request()["events"]
        self.assertEqual(self.request()["events"], first)
        self.assertFalse(self.request(ack=first[0]["id"])["events"])

    def test_same_code_twice_is_two_real_scans(self):
        self.pair()
        scan(self.session, "1234")
        scan(self.session, "1234")
        events = self.request()["events"]
        self.assertEqual(len(events), 2)
        self.assertNotEqual(events[0]["id"], events[1]["id"])

    def test_switch_target_never_routes_old_events(self):
        self.pair()
        scan(self.session, "1234")
        self.assertFalse(self.request(target="arrCode", epoch="2")["events"])
        scan(self.session, "SPX456")
        events = self.request(target="arrCode", epoch="2")["events"]
        self.assertEqual(events[0]["target"], "arrCode")
        self.assertEqual(events[0]["epoch"], "2")

    def test_bf_target(self):
        self.pair()
        self.request(target="scanInput", epoch="3")
        scan(self.session, "6977396930331")
        self.assertEqual(
            self.request(target="scanInput", epoch="3")["events"][0]["target"], "scanInput"
        )

    def test_old_focus_epoch_cannot_splice_partial(self):
        self.pair()
        self.session.feed("scanner", KEYS["A"], 0, foreground=True)
        self.request(epoch="2")
        scan(self.session, "1234")
        self.assertEqual(self.request(epoch="2")["events"][0]["code"], "1234")

    def test_stop_clears_pairing_and_is_idempotent(self):
        self.pair()
        self.request("stop")
        self.assertFalse(self.session.active())
        self.assertFalse(self.session.selected)
        self.assertTrue(self.request("stop")["ok"])

    def test_other_browser_cannot_drain_or_stop(self):
        self.pair()
        for action in ("poll", "stop", "confirm", "start"):
            with self.assertRaises(ValueError):
                self.request(action, owner="b" * 32)

    def test_new_browser_can_recover_after_old_browser_stops_polling(self):
        self.pair()
        self.now += 6
        state = self.request("start", owner="b" * 32)
        self.assertTrue(state["learning"])
        self.assertFalse(state["paired"])

    def test_invalid_start_does_not_occupy_receiver(self):
        with self.assertRaises(ValueError):
            self.request("start", target=["qCode"])
        self.assertFalse(self.session.owner)

    def test_invalid_targets_and_ack_rejected(self):
        self.pair()
        for kwargs in (
            {"target": "password"},
            {"ack": -1},
            {"ack": 100},
            {"ack": True},
            {"epoch": 42},
        ):
            with self.assertRaises(ValueError):
                self.request(**kwargs)

    def test_interrupted_scan_rejected_without_suffix_guess(self):
        self.pair()
        self.session.feed("scanner", KEYS["A"], 0, foreground=True)
        self.now += 0.6
        scan(self.session, "1234")
        self.assertFalse(self.request()["events"])
        scan(self.session, "1234")
        self.assertEqual(len(self.request()["events"]), 1)

    def test_unsupported_key_and_backspace_invalidate_frame(self):
        self.pair()
        for make in (14, 29, 56, 15, 57):
            self.session.feed("scanner", make, 0, foreground=True)
            scan(self.session, "1234")
        self.assertFalse(self.request()["events"])

    def test_length_limit(self):
        self.pair()
        scan(self.session, "A" * 81)
        self.assertFalse(self.request()["events"])
        scan(self.session, "A" * 80)
        self.assertEqual(len(self.request()["events"]), 1)

    def test_bounded_queue(self):
        self.pair()
        for _ in range(129):
            scan(self.session, "1234")
        self.assertLessEqual(len(self.session.events), 128)
        self.assertFalse(self.session.active())

    def test_bounded_learning_devices(self):
        decoder = FrameDecoder()
        for i in range(20):
            decoder.feed(str(i), 30, 0, 10)
        self.assertEqual(len(decoder.frames), 8)

    def test_native_failure_clears_session(self):
        service = RawScanner(lambda: [])
        with patch(
            "dem_bot.raw_scanner_win32.RawInputReceiver.start",
            side_effect=RuntimeError("unavailable"),
        ):
            result = service.request("start", {"owner": OWNER})
        self.assertFalse(result["ok"])
        self.assertFalse(service.session.owner)

    def test_wrapper_stop_without_receiver(self):
        service = RawScanner(lambda: [])
        self.assertTrue(service.request("stop", {"owner": OWNER})["ok"])

    @unittest.skipUnless(os.name == "nt", "Win32 transport smoke test")
    def test_native_register_and_unregister_without_focus_lease(self):
        from dem_bot.raw_scanner_win32 import RawInputReceiver

        receiver = RawInputReceiver(self.session, lambda: [])
        try:
            receiver.start()
            self.assertTrue(receiver.alive)
            self.assertTrue(receiver.hwnd)
            self.assertFalse(self.session.active())
        finally:
            receiver.close()
        self.assertFalse(receiver.alive)
        self.assertIsNone(receiver.hwnd)


if __name__ == "__main__":
    unittest.main()
