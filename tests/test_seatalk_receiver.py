import json
from pathlib import Path
import ssl
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from dem_bot import seatalk_receiver as receiver

URL = "wss://events.example.com/ws/bot"
APP = "test-app"
SECRET = "private-app-secret"
TOKEN = "private-access-token"
REGISTER = {
    "cmd": "register",
    "code": 0,
    "header": {"token": TOKEN},
    "data": {"heartbeat_interval": 15},
}
EVENT = {"event_id": "event-1", "event_type": "message_from_bot_subscriber", "event": {}}


def event(callback="callback-1"):
    return {"cmd": "event", "header": {"callback_id": callback}, "data": EVENT}


class FakeSocket:
    def __init__(self, frames, on_send=None):
        self.frames = iter(frames)
        self.sent = []
        self.on_send = on_send or (lambda frame: None)
        self.closed = False
        self.timeout = None

    def settimeout(self, timeout):
        self.timeout = timeout

    def send(self, payload):
        frame = json.loads(payload)
        self.sent.append(frame)
        self.on_send(frame)

    def recv(self):
        try:
            frame = next(self.frames)
        except StopIteration:
            return ""
        if isinstance(frame, Exception):
            raise frame
        if callable(frame):
            return frame()
        return json.dumps(frame) if isinstance(frame, dict) else frame

    def close(self, timeout=1):
        self.closed = True


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inbox = Mock()
        self.inbox.handle_event.return_value = "queued"
        self.inbox_factory = Mock(return_value=self.inbox)
        self.socket = FakeSocket([])
        self.connector = Mock(side_effect=lambda *args, **kwargs: self.socket)
        self.client = receiver.SeatalkReceiver(
            self.root / "bot.sqlite3",
            self.root,
            "local-bot",
            connector=self.connector,
            inbox_factory=self.inbox_factory,
        )
        self.addCleanup(self.client.stop)
        self.secret = patch.object(receiver.seatalk, "read_secret", return_value=SECRET)
        self.read_secret = self.secret.start()
        self.addCleanup(self.secret.stop)

    def config(self, **updates):
        value = {"enabled": True, "transport": "websocket", "url": URL}
        value.update(updates)
        (self.root / "seatalk-incoming.json").write_text(json.dumps(value))

    def connect(self):
        return self.client._run_connection({"url": URL, "app_id": APP})

    def stop_after_ack(self, frame):
        if frame["cmd"] == "ack":
            self.client.stop_event.set()

    def test_default_disabled_never_opens_socket_or_reads_saved_secret(self):
        self.assertIsNone(self.client._configuration())
        self.client.start()
        self.assertTrue(self.client.stop())
        self.connector.assert_not_called()
        self.read_secret.assert_not_called()

    def test_config_requires_explicit_endpoint_and_enabled_sources(self):
        self.config(url="")
        with self.assertRaises(receiver.ReceiverError):
            self.client._configuration()
        self.read_secret.assert_not_called()
        self.config()
        with patch.object(receiver.reconcile_bot, "settings", return_value={"enabled": False}):
            with self.assertRaises(receiver.ReceiverError):
                self.client._configuration()
        with (
            patch.object(receiver.reconcile_bot, "settings", return_value={"enabled": True}),
            patch.object(receiver.seatalk, "load_config", return_value={"app_id": APP}),
        ):
            self.assertEqual(self.client._configuration(), {"url": URL, "app_id": APP})
        self.connector.assert_not_called()

    def test_registration_uses_tls_and_events_commit_before_ack(self):
        order = []
        self.inbox.handle_event.side_effect = lambda payload: order.append("committed")

        def sent(frame):
            if frame["cmd"] == "ack":
                self.assertEqual(order, ["committed"])
                order.append("acked")
                self.client.stop_event.set()

        self.socket = FakeSocket([REGISTER, event()], sent)
        self.connect()
        self.read_secret.assert_called_once_with(APP)
        self.inbox.handle_event.assert_called_once_with(EVENT)
        self.assertEqual(order, ["committed", "acked"])
        self.assertEqual([frame["cmd"] for frame in self.socket.sent], ["register", "ack"])
        register, ack = self.socket.sent
        self.assertEqual(register["header"]["app_secret"], SECRET)
        self.assertEqual(register["header"]["app_id"], APP)
        self.assertEqual(ack["header"]["token"], TOKEN)
        self.assertEqual(ack["header"]["callback_id"], "callback-1")
        self.assertEqual(len(register["header"]["rid"]), 32)
        context = self.connector.call_args.kwargs["sslopt"]["context"]
        self.assertEqual(self.connector.call_args.kwargs["redirect_limit"], 0)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertTrue(self.socket.closed)
        for private in (SECRET, TOKEN, URL):
            self.assertNotIn(private, repr(self.client.status()))

    def test_registration_rejects_missing_token_or_error_without_event_dispatch(self):
        for frame in (
            {"cmd": "register", "code": 0},
            {"cmd": "register", "code": 1, "message": SECRET, "header": {"token": TOKEN}},
            {"cmd": "event", "header": {"token": TOKEN}, "data": EVENT},
        ):
            self.socket = FakeSocket([frame, event()])
            with self.assertRaises(receiver.ReceiverError) as caught:
                self.connect()
            self.assertNotIn(SECRET, str(caught.exception))
            self.assertTrue(self.socket.closed)
        self.inbox.handle_event.assert_not_called()

    def test_sdk_success_register_can_omit_zero_code(self):
        registration = {
            "cmd": "register",
            "header": {"app_id": APP, "token": TOKEN},
            "data": {"heartbeat_interval": 1},
        }
        self.socket = FakeSocket([registration, event()], self.stop_after_ack)
        self.connect()
        self.inbox.handle_event.assert_called_once_with(EVENT)
        self.assertEqual([frame["cmd"] for frame in self.socket.sent], ["register", "ack"])

    def test_registration_code_must_be_integer_zero_when_present(self):
        for code in (False, None, "0", 0.0, 1):
            with self.subTest(code=code):
                self.socket = FakeSocket([{**REGISTER, "code": code}, event()])
                with self.assertRaises(receiver.ReceiverError):
                    self.connect()
        self.inbox.handle_event.assert_not_called()

    def test_sdk_event_without_callback_is_processed_without_ack(self):
        self.inbox.handle_event.side_effect = lambda envelope: self.client.stop_event.set()
        self.socket = FakeSocket(
            [
                REGISTER,
                {"cmd": "event", "header": {"app_id": APP}, "data": EVENT},
            ]
        )
        self.connect()
        self.inbox.handle_event.assert_called_once_with(EVENT)
        self.assertEqual([frame["cmd"] for frame in self.socket.sent], ["register"])

    def test_empty_callback_is_optional_but_malformed_callback_is_rejected(self):
        self.inbox.handle_event.side_effect = lambda envelope: self.client.stop_event.set()
        self.socket = FakeSocket([REGISTER, event("")])
        self.connect()
        self.inbox.handle_event.assert_called_once_with(EVENT)
        self.assertEqual([frame["cmd"] for frame in self.socket.sent], ["register"])
        self.client.stop_event.clear()
        self.inbox.handle_event.reset_mock()
        self.inbox.handle_event.side_effect = None
        for callback in (None, 42, [], "bad\ncallback"):
            with self.subTest(callback=callback):
                self.socket = FakeSocket([REGISTER, event(callback)])
                with self.assertRaises(receiver.ReceiverError):
                    self.connect()
        self.inbox.handle_event.assert_not_called()

    def test_present_app_id_must_match_for_registration_and_events(self):
        for frames in (
            [{**REGISTER, "header": {"token": TOKEN, "app_id": "other-app"}}],
            [REGISTER, {**event(), "header": {"callback_id": "a", "app_id": "other-app"}}],
        ):
            self.socket = FakeSocket(frames)
            with self.assertRaises(receiver.ReceiverError):
                self.connect()
        self.inbox.handle_event.assert_not_called()

    def test_database_failure_never_acknowledges_uncommitted_event(self):
        self.socket = FakeSocket([REGISTER, event()])
        self.inbox.handle_event.side_effect = RuntimeError("private-database-error")
        with self.assertRaises(RuntimeError):
            self.connect()
        self.assertEqual([frame["cmd"] for frame in self.socket.sent], ["register"])
        self.assertTrue(self.socket.closed)

    def test_duplicate_and_ignored_events_are_acknowledged_after_inbox_returns(self):
        self.inbox.handle_event.side_effect = ["queued", "duplicate", "ignored"]
        count = []

        def sent(frame):
            if frame["cmd"] == "ack":
                count.append(frame["header"]["callback_id"])
                if len(count) == 3:
                    self.client.stop_event.set()

        self.socket = FakeSocket([REGISTER, event("a"), event("b"), event("c")], sent)
        self.connect()
        self.assertEqual(count, ["a", "b", "c"])
        self.assertEqual(self.inbox.handle_event.call_count, 3)

    def test_oversized_and_malformed_frames_never_dispatch(self):
        for frame in (b"x" * (receiver.MAX_FRAME_BYTES + 1), "not-json", "[]"):
            self.socket = FakeSocket([REGISTER, frame])
            with self.assertRaises(receiver.ReceiverError):
                self.connect()
        self.inbox.handle_event.assert_not_called()

    def test_heartbeat_uses_issued_token_and_receives_during_timeouts(self):
        moment = [0]

        def timeout():
            moment[0] = 1.1
            raise TimeoutError()

        registration = {**REGISTER, "data": {"heartbeat_interval": 1}}
        self.socket = FakeSocket([registration, timeout, event()], self.stop_after_ack)
        with patch.object(receiver.time, "monotonic", side_effect=lambda: moment[0]):
            self.connect()
        ping = [frame for frame in self.socket.sent if frame["cmd"] == "ping"]
        self.assertEqual(len(ping), 1)
        self.assertEqual(ping[0]["header"]["token"], TOKEN)

    def test_stop_closes_socket_and_unblocks_receiver(self):
        entered, closed = threading.Event(), threading.Event()

        class BlockingSocket(FakeSocket):
            def recv(inner):
                entered.set()
                closed.wait(2)
                return ""

            def close(inner, timeout=1):
                super().close(timeout)
                closed.set()

        self.socket = BlockingSocket([])
        self.client._configuration = Mock(return_value={"url": URL, "app_id": APP})
        self.client.start()
        self.assertTrue(entered.wait(1))
        self.assertTrue(self.client.stop(timeout=2))
        self.assertFalse(self.client.thread.is_alive())
        self.assertTrue(self.socket.closed)

    def test_stop_during_handshake_prevents_credential_frame(self):
        def connect(*args, **kwargs):
            self.client.stop_event.set()
            return self.socket

        self.client.connector = connect
        self.connect()
        self.assertEqual(self.socket.sent, [])
        self.assertTrue(self.socket.closed)

    def test_status_never_exposes_arbitrary_connection_exception(self):
        self.client._configuration = Mock(return_value={"url": URL, "app_id": APP})
        self.connector.side_effect = RuntimeError(SECRET + TOKEN + URL)
        self.client.stop_event.wait = Mock(
            side_effect=lambda delay: self.client.stop_event.set() or True
        )
        self.client.run()
        for private in (SECRET, TOKEN, URL):
            self.assertNotIn(private, repr(self.client.status()))


class WebSocketUrlTests(unittest.TestCase):
    def test_valid_explicit_public_tls_endpoint(self):
        self.assertEqual(receiver.validate_websocket_url(URL), URL)
        self.assertEqual(
            receiver.validate_websocket_url(URL.replace(".com", ".com:443")),
            URL.replace(".com", ".com:443"),
        )

    def test_no_cleartext_local_ip_credentials_or_query_tokens(self):
        for value in (
            None,
            "",
            "ws://events.example.com/ws",
            "wss://localhost/ws",
            "wss://127.0.0.1/ws",
            "wss://[::1]/ws",
            "wss://events.internal/ws",
            "wss://host.local/ws",
            "wss://events.example.com:444/ws",
            "wss://user:secret@events.example.com/ws",
            "wss://events.example.com/ws?token=secret",
            "wss://events.example.com/ws#token",
            "wss://events.example.com/\nsecret",
            "wss://-bad.example.com/ws",
        ):
            with self.subTest(value=value):
                with self.assertRaises(receiver.ReceiverError):
                    receiver.validate_websocket_url(value)
