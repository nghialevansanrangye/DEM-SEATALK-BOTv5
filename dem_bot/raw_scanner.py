"""Device-scoped barcode frames. No WMS operations or keyboard logging here."""

import re
import threading
import time

TARGETS = frozenset({"qCode", "arrCode", "scanInput"})
LETTERS = dict(
    zip(
        [
            16,
            17,
            18,
            19,
            20,
            21,
            22,
            23,
            24,
            25,
            30,
            31,
            32,
            33,
            34,
            35,
            36,
            37,
            38,
            44,
            45,
            46,
            47,
            48,
            49,
            50,
        ],
        "QWERTYUIOPASDFGHJKLZXCVBNM",
    )
)
DIGITS = dict(zip(range(2, 12), "1234567890"))
NUMPAD = {71: "7", 72: "8", 73: "9", 75: "4", 76: "5", 77: "6", 79: "1", 80: "2", 81: "3", 82: "0"}


class FrameDecoder:
    """US HID make codes, independent of Windows layout/IME. Enter terminates."""

    def __init__(self):
        self.frames = {}

    def clear(self):
        self.frames.clear()

    def feed(self, device, make, flags, now):
        if device not in self.frames:
            if len(self.frames) >= 8:
                return None
            self.frames[device] = {"text": "", "shift": set(), "bad": False, "time": now}
        frame = self.frames[device]
        released, extended = bool(flags & 1), bool(flags & 6)
        if make in (42, 54) and not extended:
            if released:
                frame["shift"].discard(make)
            else:
                frame["shift"].add(make)
            return None
        if released:
            return None
        if frame["text"] and now - frame["time"] > 0.5:
            frame["bad"] = True  # Never accept the tail of an interrupted scan.
        frame["time"] = now
        if make == 28:
            text = frame["text"]
            valid = not frame["bad"] and bool(re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,79}", text))
            del self.frames[device]
            return text if valid else ""
        char = None
        if not extended:
            char = LETTERS.get(make)
            if make in DIGITS and not frame["shift"]:
                char = DIGITS[make]
            if make == 12:
                char = "_" if frame["shift"] else "-"
            if make in NUMPAD:
                char = NUMPAD[make]
        if char is None or len(frame["text"]) >= 80:
            frame["bad"] = True
        else:
            frame["text"] += char
        return None


class ScannerSession:
    """Short focus lease, one browser owner, bounded acknowledged delivery."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.RLock()
        self.decoder = FrameDecoder()
        self.owner = ""
        self.target = ""
        self.epoch = ""
        self.deadline = 0.0
        self.selected = ""
        self.learning = False
        self.candidate = None
        self.events = []
        self.sequence = 0
        self.notice = ""
        self.last_request = 0.0

    def active(self):
        return bool(self.target and self.clock() < self.deadline)

    def request(self, action, payload):
        if not isinstance(payload, dict):
            raise ValueError("Yêu cầu máy quét không hợp lệ.")
        owner = payload.get("owner")
        if not isinstance(owner, str) or not re.fullmatch(r"[a-f0-9-]{16,64}", owner):
            raise ValueError("Phiên máy quét không hợp lệ.")
        target, epoch, ack = (
            payload.get("target", ""),
            payload.get("epoch", ""),
            payload.get("ack", 0),
        )
        if action in ("start", "poll"):
            if (
                not isinstance(target, str)
                or target not in TARGETS | {""}
                or not isinstance(epoch, str)
                or len(epoch) > 64
            ):
                raise ValueError("Ô quét không hợp lệ.")
            if type(ack) is not int or not 0 <= ack <= self.sequence:
                raise ValueError("Xác nhận máy quét không hợp lệ.")
        with self.lock:
            if action == "start" and self.owner and self.clock() - self.last_request > 5:
                self._clear_target()
                self.owner = ""  # Recover after a crashed/reloaded browser stops polling.
            if self.owner and owner != self.owner:
                raise ValueError("Máy quét đang dùng ở cửa sổ DEM khác. Tắt tại cửa sổ đó trước.")
            if action == "start":
                if self.owner:
                    raise ValueError("Máy quét đã được bật.")
                self.owner = owner
                self.learning = True
                self.selected = ""
                self.candidate = None
                self.notice = "Quét cùng một mã hai lần để nhận diện máy quét."
            elif owner != self.owner:
                if action == "stop" and not self.owner:
                    return {"ok": True}
                raise ValueError("Bật máy quét trước.")
            elif action == "confirm":
                if not self.candidate or self.candidate["count"] < 2:
                    raise ValueError("Cần quét cùng mã hai lần từ cùng thiết bị.")
                self.selected = self.candidate["device"]
                self.candidate = None
                self.learning = False
                self.notice = "Đã ghép máy quét. Chọn ô quét để bắt đầu."
                self._clear_target()
            elif action == "stop":
                self._clear_target()
                self.owner = self.selected = ""
                self.learning = False
                self.candidate = None
            elif action != "poll":
                raise ValueError("Thao tác máy quét không hợp lệ.")
            if action in ("start", "poll"):
                self.events = [e for e in self.events if e["id"] > ack]
                if (target, epoch) != (self.target, self.epoch) or not self.active():
                    self._clear_target()
                self.target, self.epoch = target, epoch
                self.deadline = self.clock() + 1.0 if target else 0.0
            self.last_request = self.clock()
            return {
                "ok": True,
                "learning": self.learning,
                "paired": bool(self.selected),
                "candidate": (
                    {"code": self.candidate["code"], "count": self.candidate["count"]}
                    if self.candidate
                    else None
                ),
                "events": list(self.events),
                "message": self.notice,
            }

    def _clear_target(self):
        if self.events:
            self.notice = "Đã bỏ mã chưa xử lý khi chuyển ô. Quét lại tại ô cần dùng."
        self.target = self.epoch = ""
        self.deadline = 0.0
        self.events.clear()
        self.decoder.clear()

    def feed(self, device, make, flags, *, foreground):
        with self.lock:
            if not foreground or not self.active():
                self.decoder.clear()
                return
            if not device or (not self.learning and device != self.selected):
                return
            code = self.decoder.feed(device, make, flags, self.clock())
            if code is None:
                return
            if not code:
                self.notice = (
                    "Mã quét không nguyên vẹn hoặc không hỗ trợ. Quét lại mã (USB HID US + Enter)."
                )
                return
            if self.learning:
                previous = self.candidate
                count = (
                    previous["count"] + 1
                    if previous and (previous["device"], previous["code"]) == (device, code)
                    else 1
                )
                self.candidate = {"device": device, "code": code, "count": min(count, 2)}
                return
            if len(self.events) >= 128:
                self.notice = "Hàng đợi máy quét đầy. Dừng quét và kiểm tra lại số lượng."
                self.deadline = 0.0
                return
            self.sequence += 1
            self.events.append(
                {"id": self.sequence, "target": self.target, "epoch": self.epoch, "code": code}
            )


class RawScanner:
    """Lazy Windows receiver; never enabled by merely opening DEM."""

    def __init__(self, titles):
        self.session = ScannerSession()
        self.titles = titles
        self.receiver = None
        self.lock = threading.RLock()

    def request(self, action, payload=None):
        try:
            with self.lock:
                result = self.session.request(action, payload)
                if action == "start" and self.receiver is None:
                    from .raw_scanner_win32 import RawInputReceiver

                    receiver = RawInputReceiver(self.session, self.titles)
                    try:
                        receiver.start()
                    except Exception:
                        self.close()
                        raise
                    self.receiver = receiver
                if action == "stop":
                    self.close()
                elif self.receiver is None or not self.receiver.alive:
                    raise ValueError("Bộ nhận máy quét đã dừng. Tắt rồi bật lại máy quét.")
                return result
        except (ValueError, OSError, RuntimeError) as error:
            return {"ok": False, "error": str(error)}

    def close(self):
        with self.lock:
            receiver, self.receiver = self.receiver, None
            if receiver is not None:
                receiver.close()
            with self.session.lock:
                self.session._clear_target()
                self.session.owner = self.session.selected = ""
                self.session.candidate = None
                self.session.learning = False
