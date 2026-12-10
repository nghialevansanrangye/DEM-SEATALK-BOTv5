"""Win32 Raw Input transport. No hooks, injected keys, or global IME changes."""

import ctypes as ct
from ctypes import wintypes as wt
import os
import threading
import uuid


class RawInputReceiver:
    def __init__(self, session, titles):
        self.session, self.titles = session, titles
        self.ready = threading.Event()
        self.thread = None
        self.hwnd = None
        self.user = None
        self.error = ""

    @property
    def alive(self):
        return bool(self.thread and self.thread.is_alive() and not self.error)

    def start(self):
        if os.name != "nt":
            raise ValueError("Raw Input cần Windows và máy quét USB HID.")
        self.thread = threading.Thread(target=self._run, name="dem-raw-scanner", daemon=True)
        self.thread.start()
        if not self.ready.wait(5) or self.error:
            self.close()
            raise RuntimeError(self.error or "Không khởi động được bộ nhận máy quét.")

    def close(self):
        if self.hwnd and self.user:
            self.user.PostMessageW(self.hwnd, 0x0010, 0, 0)
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(3)

    def _run(self):
        try:
            self._message_loop()
        except Exception:
            self.error = "Không khởi động hoặc duy trì được Raw Input trên Windows."
        finally:
            self.ready.set()

    def _message_loop(self):
        user = self.user = ct.WinDLL("user32", use_last_error=True)
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        result_t = ct.c_ssize_t
        callback_t = ct.WINFUNCTYPE(result_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

        class WindowClass(ct.Structure):
            _fields_ = [
                ("style", wt.UINT),
                ("proc", callback_t),
                ("classExtra", ct.c_int),
                ("windowExtra", ct.c_int),
                ("instance", wt.HINSTANCE),
                ("icon", wt.HICON),
                ("cursor", wt.HANDLE),
                ("background", wt.HBRUSH),
                ("menu", wt.LPCWSTR),
                ("name", wt.LPCWSTR),
            ]

        class Device(ct.Structure):
            _fields_ = [
                ("page", wt.USHORT),
                ("usage", wt.USHORT),
                ("flags", wt.DWORD),
                ("target", wt.HWND),
            ]

        class Header(ct.Structure):
            _fields_ = [
                ("type", wt.DWORD),
                ("size", wt.DWORD),
                ("device", wt.HANDLE),
                ("param", wt.WPARAM),
            ]

        class Keyboard(ct.Structure):
            _fields_ = [
                ("make", wt.USHORT),
                ("flags", wt.USHORT),
                ("reserved", wt.USHORT),
                ("vkey", wt.USHORT),
                ("message", wt.UINT),
                ("extra", wt.ULONG),
            ]

        def signature(lib, name, args, result):
            fn = getattr(lib, name)
            fn.argtypes, fn.restype = args, result
            return fn

        signature(kernel, "GetModuleHandleW", [wt.LPCWSTR], wt.HMODULE)
        signature(user, "RegisterClassW", [ct.POINTER(WindowClass)], wt.ATOM)
        signature(user, "UnregisterClassW", [wt.LPCWSTR, wt.HINSTANCE], wt.BOOL)
        signature(
            user,
            "CreateWindowExW",
            [
                wt.DWORD,
                wt.LPCWSTR,
                wt.LPCWSTR,
                wt.DWORD,
                ct.c_int,
                ct.c_int,
                ct.c_int,
                ct.c_int,
                wt.HWND,
                wt.HMENU,
                wt.HINSTANCE,
                ct.c_void_p,
            ],
            wt.HWND,
        )
        signature(user, "DefWindowProcW", [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], result_t)
        signature(user, "RegisterRawInputDevices", [ct.POINTER(Device), wt.UINT, wt.UINT], wt.BOOL)
        signature(
            user,
            "GetRawInputData",
            [wt.HANDLE, wt.UINT, ct.c_void_p, ct.POINTER(wt.UINT), wt.UINT],
            wt.UINT,
        )
        signature(
            user,
            "GetRawInputDeviceInfoW",
            [wt.HANDLE, wt.UINT, ct.c_void_p, ct.POINTER(wt.UINT)],
            wt.UINT,
        )
        signature(user, "GetForegroundWindow", [], wt.HWND)
        signature(user, "GetWindowTextW", [wt.HWND, wt.LPWSTR, ct.c_int], ct.c_int)
        signature(user, "GetClassNameW", [wt.HWND, wt.LPWSTR, ct.c_int], ct.c_int)
        signature(user, "GetMessageW", [ct.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT], wt.BOOL)
        signature(user, "TranslateMessage", [ct.POINTER(wt.MSG)], wt.BOOL)
        signature(user, "DispatchMessageW", [ct.POINTER(wt.MSG)], result_t)
        signature(user, "PostMessageW", [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], wt.BOOL)
        signature(user, "DestroyWindow", [wt.HWND], wt.BOOL)
        signature(user, "PostQuitMessage", [ct.c_int], None)

        def foreground():
            hwnd = user.GetForegroundWindow()
            title, kind = ct.create_unicode_buffer(512), ct.create_unicode_buffer(64)
            user.GetWindowTextW(hwnd, title, len(title))
            user.GetClassNameW(hwnd, kind, len(kind))
            return kind.value == "Chrome_WidgetWin_1" and any(
                title.value in (name, name + " - Google Chrome") for name in self.titles() if name
            )

        def read(handle):
            with self.session.lock:
                if not self.session.active() or not foreground():
                    self.session.decoder.clear()
                    return  # Do not even decode keys outside a leased DEM scan field.
            size = wt.UINT()
            if (
                user.GetRawInputData(handle, 0x10000003, None, ct.byref(size), ct.sizeof(Header))
                == 0xFFFFFFFF
            ):
                return
            if not ct.sizeof(Header) + ct.sizeof(Keyboard) <= size.value <= 1024:
                return
            buf = ct.create_string_buffer(size.value)
            if (
                user.GetRawInputData(handle, 0x10000003, buf, ct.byref(size), ct.sizeof(Header))
                != size.value
            ):
                return
            header = Header.from_buffer_copy(buf)
            if header.type != 1 or not header.device:
                return
            # Device names stay in memory; never log, expose or persist keystrokes.
            length = wt.UINT(1024)
            name = ct.create_unicode_buffer(length.value)
            if (
                user.GetRawInputDeviceInfoW(header.device, 0x20000007, name, ct.byref(length))
                == 0xFFFFFFFF
            ):
                return
            key = Keyboard.from_buffer_copy(buf, ct.sizeof(Header))
            self.session.feed(name.value, key.make, key.flags, foreground=foreground())

        @callback_t
        def callback(hwnd, message, wparam, lparam):
            try:
                if message == 0x00FF:
                    read(lparam)
                elif message == 0x0010:
                    user.DestroyWindow(hwnd)
                    return 0
                elif message == 0x0002:
                    user.PostQuitMessage(0)
                    return 0
            except Exception:
                self.error = "Bộ nhận máy quét gặp lỗi. Tắt rồi bật lại máy quét."
                with self.session.lock:
                    self.session._clear_target()
            return user.DefWindowProcW(hwnd, message, wparam, lparam)

        instance = kernel.GetModuleHandleW(None)
        name = "DEM.RawScanner." + uuid.uuid4().hex
        cls = WindowClass(proc=callback, instance=instance, name=name)
        if not user.RegisterClassW(ct.byref(cls)):
            raise ct.WinError(ct.get_last_error())
        registered = False
        try:
            self.hwnd = user.CreateWindowExW(
                0, name, name, 0, 0, 0, 0, 0, wt.HWND(-3), None, instance, None
            )
            if not self.hwnd:
                raise ct.WinError(ct.get_last_error())
            # INPUTSINK is needed because Chrome is a separate process. No NOLEGACY:
            # scan fields suppress legacy input locally, other apps remain untouched.
            device = Device(1, 6, 0x100, self.hwnd)
            if not user.RegisterRawInputDevices(ct.byref(device), 1, ct.sizeof(Device)):
                raise ct.WinError(ct.get_last_error())
            registered = True
            self.ready.set()
            message = wt.MSG()
            while True:
                status = user.GetMessageW(ct.byref(message), None, 0, 0)
                if status == -1:
                    raise ct.WinError(ct.get_last_error())
                if status == 0:
                    break
                user.TranslateMessage(ct.byref(message))
                user.DispatchMessageW(ct.byref(message))
        finally:
            if registered:
                device = Device(1, 6, 1, None)
                user.RegisterRawInputDevices(ct.byref(device), 1, ct.sizeof(Device))
            if self.hwnd:
                user.DestroyWindow(self.hwnd)
                self.hwnd = None
            user.UnregisterClassW(name, instance)
