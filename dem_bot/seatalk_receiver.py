"""Receive bot commands over an explicitly enabled, authenticated WebSocket.

The SDK endpoint is available to setup, but reception remains disabled until a
local configuration explicitly enables it. Saved credentials are not sent merely
because this module is imported or the desktop application starts.
"""

import ipaddress
import json
import math
from pathlib import Path
import re
import ssl
import threading
import time
from urllib.parse import urlsplit
import uuid

from . import reconcile_bot, seatalk

MAX_FRAME_BYTES = 1024 * 1024
MAX_CONFIG_BYTES = 32 * 1024
# SeaTalk OAPI SDK v0.0.3, protocol.DEFAULT_WEB_SOCKET_URL.
DEFAULT_WEBSOCKET_URL = "wss://ws-openapi.haiserve.com/ws/bot"


class ReceiverError(ValueError):
    """Only fixed, locally authored messages may be displayed to the user."""


class ReceiverKicked(ReceiverError):
    pass


def validate_websocket_url(value):
    """Accept an explicit TLS endpoint, never credentials in URLs or local hosts."""
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise ReceiverError("Cần URL WebSocket từ trang cấu hình bot SeaTalk.")
    if any(ord(c) <= 32 or ord(c) >= 127 for c in value):
        raise ReceiverError("URL WebSocket không hợp lệ.")
    try:
        parsed = urlsplit(value)
        hostname, port = parsed.hostname, parsed.port
    except ValueError:
        raise ReceiverError("URL WebSocket không hợp lệ.") from None
    if (
        parsed.scheme != "wss"
        or not hostname
        or port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or "." not in hostname
        or hostname.endswith((".", ".local", ".localhost", ".internal", ".test"))
        or not re.fullmatch(r"[A-Za-z0-9.-]+", hostname)
    ):
        raise ReceiverError("Chỉ dùng URL wss:// công khai từ cấu hình SeaTalk, cổng 443.")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise ReceiverError("Cần tên miền WebSocket do SeaTalk cung cấp.")
    labels = hostname.split(".")
    if labels[-1].isdigit() or any(
        not label or label.startswith("-") or label.endswith("-") for label in labels
    ):
        raise ReceiverError("Tên miền WebSocket không hợp lệ.")
    return value


def _default_connector(url, **options):
    try:
        import websocket
    except ImportError:
        raise ReceiverError("Chạy lại CAI_BOT.bat để cài thư viện nhận lệnh SeaTalk.") from None
    return websocket.create_connection(url, **options)


def _inbox_factory(db, data_dir, owner):
    from .seatalk_inbox import CommandInbox

    return CommandInbox(db, data_dir, owner)


class SeatalkReceiver:
    def __init__(self, db, data_dir, owner, connector=None, inbox_factory=None):
        self.db, self.data_dir, self.owner = db, Path(data_dir), owner
        self.connector = connector or _default_connector
        self.inbox_factory = inbox_factory or _inbox_factory
        self.stop_event = threading.Event()
        self.thread = None
        self._socket = None
        self._socket_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._state = "disabled"
        self._detail = "Chưa cấu hình nhận lệnh SeaTalk; chạy CAU_HINH_NHAN_LENH_SEATALK.bat."

    def _set_status(self, state, detail):
        with self._state_lock:
            self._state, self._detail = state, detail

    def status(self):
        with self._state_lock:
            return {"state": self._state, "detail": self._detail}

    def start(self):
        with self._state_lock:
            if self.thread is not None or self.stop_event.is_set():
                return self
            self.thread = threading.Thread(target=self.run, daemon=True, name="SeaTalk-commands")
            self.thread.start()
        return self

    def stop(self, timeout=5):
        self.stop_event.set()
        self._close_socket()
        thread = self.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        return thread is None or not thread.is_alive()

    def _close_socket(self):
        with self._socket_lock:
            connection, self._socket = self._socket, None
        if connection is not None:
            try:
                connection.close(timeout=1)
            except TypeError:
                try:
                    connection.close()
                except Exception:
                    pass
            except Exception:
                pass

    def _configuration(self):
        path = self.data_dir / "seatalk-incoming.json"
        if not path.is_file():
            return None
        try:
            body = path.read_bytes()
            if len(body) > MAX_CONFIG_BYTES:
                raise ValueError()
            config = json.loads(body)
            if not isinstance(config, dict) or type(config.get("enabled")) is not bool:
                raise ValueError()
        except (OSError, ValueError):
            raise ReceiverError("Cấu hình nhận lệnh SeaTalk không hợp lệ.") from None
        if not config["enabled"]:
            return None
        if config.get("transport") != "websocket":
            raise ReceiverError("Cấu hình nhận lệnh chưa chọn WebSocket.")
        url = validate_websocket_url(config.get("url"))
        if not reconcile_bot.settings(self.data_dir).get("enabled"):
            raise ReceiverError("Cấu hình Google Sheets trước khi bật nhận lệnh SeaTalk.")
        destination = seatalk.load_config(self.data_dir)
        if destination is None:
            raise ReceiverError("Cấu hình nơi nhận SeaTalk trước khi bật nhận lệnh.")
        return {"url": url, "app_id": destination["app_id"]}

    @staticmethod
    def _send(connection, command, **headers):
        connection.send(
            json.dumps({"cmd": command, "header": {"rid": uuid.uuid4().hex, **headers}})
        )

    @staticmethod
    def _decode(raw):
        if not isinstance(raw, (str, bytes)):
            raise ReceiverError("Phản hồi nhận lệnh SeaTalk không hợp lệ.")
        size = len(raw.encode("utf-8")) if isinstance(raw, str) else len(raw)
        if size > MAX_FRAME_BYTES:
            raise ReceiverError("Sự kiện SeaTalk vượt giới hạn dung lượng.")
        if not raw:
            raise ReceiverError("Kết nối nhận lệnh SeaTalk đã đóng.")
        try:
            frame = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ReceiverError("SeaTalk gửi sự kiện không hợp lệ.") from None
        if not isinstance(frame, dict):
            raise ReceiverError("SeaTalk gửi sự kiện không hợp lệ.")
        return frame

    @staticmethod
    def _timeout(error):
        return (
            isinstance(error, TimeoutError) or type(error).__name__ == "WebSocketTimeoutException"
        )

    def _run_connection(self, config, inbox=None):
        """Register, process events, then acknowledge only a committed inbox result."""
        url = validate_websocket_url(config["url"])
        if self.stop_event.is_set():
            return
        secret = seatalk.read_secret(config["app_id"])
        context = ssl.create_default_context()
        connection = self.connector(
            url,
            timeout=10,
            enable_multithread=True,
            redirect_limit=0,
            sslopt={"context": context},
        )
        with self._socket_lock:
            self._socket = connection
        try:
            if self.stop_event.is_set():
                return
            connection.settimeout(1)
            self._send(connection, "register", app_id=config["app_id"], app_secret=secret)
            token, heartbeat = None, 15.0
            deadline = time.monotonic() + 10
            last_seen = last_ping = time.monotonic()
            while not self.stop_event.is_set():
                now = time.monotonic()
                if token is None and now >= deadline:
                    raise ReceiverError("SeaTalk chưa xác nhận đăng ký nhận lệnh.")
                if token is not None:
                    if now - last_seen > max(75, 2 * heartbeat):
                        raise ReceiverError("Kết nối nhận lệnh SeaTalk không phản hồi.")
                    if now - last_ping >= heartbeat:
                        self._send(connection, "ping", token=token)
                        last_ping = now
                try:
                    raw = connection.recv()
                except Exception as error:
                    if self._timeout(error):
                        continue
                    raise ReceiverError("Kết nối nhận lệnh SeaTalk bị gián đoạn.") from None
                if self.stop_event.is_set():
                    return
                frame = self._decode(raw)
                last_seen = time.monotonic()
                command = frame.get("cmd")
                header = frame.get("header")
                if not isinstance(header, dict):
                    header = {}
                if "app_id" in header and header["app_id"] != config["app_id"]:
                    raise ReceiverError("SeaTalk trả sự kiện cho ứng dụng khác.")
                if command == "kick":
                    raise ReceiverKicked("SeaTalk yêu cầu kết nối lại; chờ trước khi thử lại.")
                if token is None:
                    candidate = header.get("token")
                    # The SDK serializes code with omitempty, so a successful
                    # zero-code registration can legitimately omit the field.
                    code = frame.get("code", 0)
                    if (
                        command != "register"
                        or type(code) is not int
                        or code != 0
                        or not isinstance(candidate, str)
                        or not 1 <= len(candidate) <= 2048
                        or any(ord(c) < 33 or ord(c) > 126 for c in candidate)
                    ):
                        raise ReceiverError(
                            "SeaTalk chưa chấp nhận đăng ký. Kiểm tra App ID/Secret và chế độ WebSocket."
                        )
                    token = candidate
                    interval = frame.get("data", {})
                    interval = (
                        interval.get("heartbeat_interval", 15) if isinstance(interval, dict) else 15
                    )
                    if type(interval) in (int, float) and math.isfinite(interval) and interval > 0:
                        heartbeat = min(300.0, max(1.0, float(interval)))
                    last_ping = time.monotonic()
                    if inbox is None:
                        inbox = self.inbox_factory(self.db, self.data_dir, self.owner)
                    self._set_status(
                        "connected",
                        "Đã kết nối nhận lệnh SeaTalk. Có thể dùng các lệnh trong Chức năng bot.",
                    )
                    continue
                if command == "event":
                    callback = header.get("callback_id", "")
                    if (
                        not isinstance(callback, str)
                        or len(callback) > 512
                        or any(ord(c) < 32 for c in callback)
                        or not isinstance(frame.get("data"), dict)
                    ):
                        raise ReceiverError("Sự kiện nhận lệnh SeaTalk chưa đầy đủ.")
                    # If the inbox transaction fails, no ACK is sent. Redelivery
                    # can then safely retry its durable, deduplicated enqueue.
                    inbox.handle_event(frame["data"])
                    if self.stop_event.is_set():
                        return
                    if callback:
                        self._send(connection, "ack", token=token, callback_id=callback)
        finally:
            self._close_socket()

    def run(self):
        backoff = 1
        inbox = None
        try:
            while not self.stop_event.is_set():
                try:
                    config = self._configuration()
                    if config is None:
                        self._set_status(
                            "disabled",
                            "Chạy CAU_HINH_NHAN_LENH_SEATALK.bat để bật nhận lệnh SeaTalk.",
                        )
                        self.stop_event.wait(2)
                        continue
                    if inbox is None:
                        inbox = self.inbox_factory(self.db, self.data_dir, self.owner)
                    inbox.start()
                    self._set_status("connecting", "Đang kết nối nhận lệnh SeaTalk.")
                    self._run_connection(config, inbox)
                    backoff = 1
                    if not self.stop_event.is_set():
                        self._set_status(
                            "error", "Kết nối nhận lệnh đã đóng; bot đang kết nối lại."
                        )
                except ReceiverKicked as error:
                    self._set_status("error", str(error))
                    backoff = 30
                except ReceiverError as error:
                    self._set_status("error", str(error))
                except Exception:
                    # Never include remote frames, URLs, tokens or exception text.
                    self._set_status(
                        "error", "Chưa nhận được lệnh SeaTalk. Kiểm tra cấu hình và mạng."
                    )
                if self.stop_event.wait(backoff):
                    break
                backoff = min(backoff * 2, 30)
        finally:
            if inbox is not None:
                inbox.stop()
            self._close_socket()
            self._set_status("disabled", "Đã dừng nhận lệnh SeaTalk.")
