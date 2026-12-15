"""Launch ordinary Chrome app windows without overriding browser window state.

The launcher reads Chrome's profile-name metadata only. Authentication stays in
Chrome; this module never opens its cookie or password databases.
"""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from urllib.parse import urlsplit

CHROME_MISSING = "Chưa tìm thấy Google Chrome. Cài Chrome rồi mở lại bot."
WINDOW_ERROR = "Chưa mở được nút nổi trong Chrome. Đóng bản bot cũ rồi mở lại."


def _valid_profile(value):
    return isinstance(value, str) and re.fullmatch(r"(?:Default|Profile [0-9]{1,6})", value)


def _environment_value(environ, name):
    # Windows environment names are case-insensitive, including when a caller
    # passes an ordinary mapping rather than os.environ.
    return next(
        (value for key, value in environ.items() if key.casefold() == name.casefold()), None
    )


def last_used_profile(local_app_data):
    """Read only the profile directory name, without reading browser secrets."""
    if not local_app_data:
        return None
    path = Path(local_app_data) / "Google" / "Chrome" / "User Data" / "Local State"
    try:
        with path.open("rb") as source:
            payload = source.read(2 * 1024 * 1024 + 1)
        if len(payload) > 2 * 1024 * 1024:
            return None
        value = json.loads(payload).get("profile", {}).get("last_used")
        return value if _valid_profile(value) else None
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def find_chrome(environ=None):
    environ = os.environ if environ is None else environ
    candidates = []
    configured = _environment_value(environ, "DEM_CHROME_PATH")
    if configured:
        candidates.append(Path(configured))
    for name in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        directory = _environment_value(environ, name)
        if directory:
            candidates.append(Path(directory) / "Google" / "Chrome" / "Application" / "chrome.exe")
    discovered = shutil.which("chrome.exe")
    if discovered:
        candidates.append(Path(discovered))
    for candidate in candidates:
        if candidate.name.casefold() == "chrome.exe" and candidate.is_file():
            return candidate
    raise ValueError(CHROME_MISSING)


class ChromeLauncher:
    def __init__(self, executable=None, profile_directory=None, *, environ=None, popen=None):
        environ = os.environ if environ is None else environ
        self.executable = Path(executable) if executable is not None else find_chrome(environ)
        if self.executable.name.casefold() != "chrome.exe" or not self.executable.is_file():
            raise ValueError(CHROME_MISSING)
        if profile_directory is not None and not _valid_profile(profile_directory):
            raise ValueError("Hồ sơ Chrome không hợp lệ.")
        self.profile_directory = profile_directory or last_used_profile(
            _environment_value(environ, "LOCALAPPDATA")
        )
        self._popen = popen or subprocess.Popen

    def _launch(self, arguments):
        args = [str(self.executable), "--no-first-run", "--no-default-browser-check"]
        if self.profile_directory:
            args.append("--profile-directory=" + self.profile_directory)
        args.extend(arguments)
        options = {"shell": False, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            return self._popen(args, **options)
        except OSError:
            raise ValueError("Không mở được Google Chrome. Kiểm tra Chrome trên máy.") from None

    def open_app(self, url, title, width, height, x, y):
        try:
            parsed = urlsplit(url)
            valid = (
                parsed.scheme == "http"
                and parsed.hostname == "127.0.0.1"
                and parsed.port is not None
                and 1 <= parsed.port <= 65535
                and parsed.path == "/desktop/open"
                and not parsed.username
                and not parsed.password
                and not parsed.fragment
                and not any(ord(char) <= 32 or ord(char) == 127 for char in url)
            )
        except (TypeError, ValueError):
            valid = False
        if (
            not valid
            or not isinstance(title, str)
            or not 1 <= len(title) <= 160
            or any(ord(char) < 32 or ord(char) == 127 for char in title)
            or any(type(value) is not int for value in (width, height, x, y))
            or width < 1
            or height < 1
        ):
            raise ValueError("Địa chỉ hoặc kích thước cửa sổ bot không hợp lệ.")
        # Chrome may reuse the user's browser process. Process-wide geometry
        # switches can then affect ordinary windows opened later. Position only
        # our verified HWND through _Win32Window.place after the app loads.
        return self._launch([f"--app={url}"])


@dataclass(frozen=True)
class WorkArea:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top


@dataclass(frozen=True)
class Geometry:
    x: int
    y: int
    width: int
    height: int

    def as_dict(self):
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


def widget_geometry(area, opened=False, expanded=False, margin=12):
    if type(opened) is not bool or type(expanded) is not bool:
        raise ValueError("Trạng thái cửa sổ không hợp lệ.")
    if area.width < 1 or area.height < 1:
        raise ValueError("Chưa xác định được vùng màn hình.")
    if opened and expanded:
        margin = max(margin, 28)
    margin = min(max(0, margin), max(0, (min(area.width, area.height) - 1) // 2))
    width, height = (
        (area.width - 2 * margin, area.height - 2 * margin)
        if opened and expanded
        else (480, 760) if opened else (64, 64)
    )
    width = min(width, area.width - 2 * margin)
    height = min(height, area.height - 2 * margin)
    return Geometry(area.right - width - margin, area.bottom - height - margin, width, height)


class _Win32Window:
    """Small Win32 boundary; every mutation re-checks the exact app title."""

    def __init__(self):
        if os.name != "nt":
            raise ValueError("Nút nổi desktop dùng Windows và Google Chrome.")
        import ctypes
        from ctypes import wintypes

        self.ctypes, self.types = ctypes, wintypes
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self._callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.user.EnumWindows.argtypes = [self._callback, wintypes.LPARAM]
        self.user.EnumWindows.restype = wintypes.BOOL
        self.user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.IsWindow.argtypes = [wintypes.HWND]
        self.user.IsWindowVisible.argtypes = [wintypes.HWND]
        self.user.SystemParametersInfoW.argtypes = [
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            wintypes.UINT,
        ]
        self.user.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        self.user.PostMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        self.user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user.SetForegroundWindow.argtypes = [wintypes.HWND]
        try:
            self.user.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            self.user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except AttributeError:
            self.user.SetProcessDPIAware()

    def _text(self, hwnd, name):
        buffer = self.ctypes.create_unicode_buffer(512)
        getattr(self.user, name)(hwnd, buffer, len(buffer))
        return buffer.value

    def owns_window(self, hwnd, title):
        return bool(
            hwnd
            and self.user.IsWindow(hwnd)
            and self._text(hwnd, "GetClassNameW") == "Chrome_WidgetWin_1"
            and self._text(hwnd, "GetWindowTextW") in (title, title + " - Google Chrome")
        )

    def find_window(self, title):
        found = []

        @self._callback
        def visit(hwnd, _parameter):
            if self.user.IsWindowVisible(hwnd) and self.owns_window(hwnd, title):
                found.append(hwnd)
                return False
            return True

        self.user.EnumWindows(visit, 0)
        return found[0] if found else None

    def work_area(self):
        area = self.types.RECT()
        if self.user.SystemParametersInfoW(0x0030, 0, self.ctypes.byref(area), 0):
            return WorkArea(area.left, area.top, area.right, area.bottom)
        return WorkArea(0, 0, self.user.GetSystemMetrics(0), self.user.GetSystemMetrics(1))

    def place(self, hwnd, title, geometry, collapsed):
        if not self.owns_window(hwnd, title):
            return False
        # Preserve Chrome's frame, minimized state, visibility and Z order.
        # Only explicit app actions may resize its own window.
        return bool(
            self.user.SetWindowPos(
                hwnd,
                None,
                geometry.x,
                geometry.y,
                geometry.width,
                geometry.height,
                0x0004 | 0x0010,  # NOZORDER | NOACTIVATE (no SHOWWINDOW)
            )
        )

    def focus(self, hwnd, title):
        if self.owns_window(hwnd, title):
            self.user.ShowWindow(hwnd, 9)
            self.user.SetForegroundWindow(hwnd)

    def close(self, hwnd, title):
        if self.owns_window(hwnd, title):
            self.user.PostMessageW(hwnd, 0x0010, 0, 0)


class ChromeWidgetWindow:
    def __init__(
        self,
        url,
        launcher=None,
        title=None,
        on_closed=None,
        *,
        native=None,
        startup_timeout=20,
        poll_interval=0.5,
    ):
        if not isinstance(title, str) or not title or len(title) > 160:
            raise ValueError("Tên cửa sổ bot không hợp lệ.")
        self.url, self.title = url, title
        self.launcher = launcher or ChromeLauncher()
        self.native = native or _Win32Window()
        self.on_closed = on_closed or (lambda: None)
        self.startup_timeout, self.poll_interval = startup_timeout, poll_interval
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._finished = threading.Event()
        self._thread = self._process = None
        self._hwnd = None
        self._opened = self._expanded = False
        self._error = ""

    @property
    def running(self):
        return self._thread is not None and not self._stop.is_set() and not self._finished.is_set()

    @property
    def error(self):
        return self._error

    def start(self):
        with self._lock:
            if self.running:
                return self
            if self._thread is not None or self._stop.is_set():
                raise ValueError(WINDOW_ERROR)
            geometry = widget_geometry(self.native.work_area(), opened=True)
            self._process = self.launcher.open_app(
                self.url, self.title, geometry.width, geometry.height, geometry.x, geometry.y
            )
            self._thread = threading.Thread(target=self._watch, daemon=True, name="Chrome-widget")
            self._thread.start()
        return self

    def _apply(self):
        geometry = widget_geometry(self.native.work_area(), True, self._expanded)
        if self._hwnd is not None:
            if not self.native.place(self._hwnd, self.title, geometry, not self._opened):
                raise ValueError(WINDOW_ERROR)
        return {"ok": True, "open": self._opened, "expanded": self._expanded, **geometry.as_dict()}

    def set_state(self, open, expanded=False):
        if type(open) is not bool or type(expanded) is not bool:
            raise ValueError("Trạng thái cửa sổ không hợp lệ.")
        with self._lock:
            if self._stop.is_set() or self._finished.is_set():
                raise ValueError("Bot đã đóng.")
            self._opened, self._expanded = open, bool(open and expanded)
            return self._apply()

    def focus(self):
        with self._lock:
            if self._hwnd is not None and not self._stop.is_set():
                self.native.focus(self._hwnd, self.title)

    def _watch(self):
        notify = False
        try:
            deadline = time.monotonic() + self.startup_timeout
            while not self._stop.is_set():
                hwnd = self.native.find_window(self.title)
                if hwnd is not None:
                    with self._lock:
                        self._hwnd = hwnd
                        if self._stop.is_set():
                            break
                        self._apply()
                    break
                if time.monotonic() >= deadline:
                    self._error = WINDOW_ERROR
                    notify = True
                    return
                self._stop.wait(self.poll_interval)
            while not self._stop.wait(self.poll_interval):
                with self._lock:
                    if not self.native.owns_window(self._hwnd, self.title):
                        notify = True
                        break
        except Exception:
            self._error = WINDOW_ERROR
            notify = not self._stop.is_set()
        finally:
            self._finished.set()
            if notify and not self._stop.is_set():
                try:
                    self.on_closed()
                except Exception:
                    pass

    def wait(self, timeout=None):
        return self._finished.wait(timeout)

    def stop(self):
        self._stop.set()
        with self._lock:
            hwnd, self._hwnd = self._hwnd, None
            if hwnd is not None:
                self.native.close(hwnd, self.title)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        self._finished.set()
