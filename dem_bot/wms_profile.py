"""Exclusive access to DEM's persistent WMS browser profile.

The profile is an app-owned sibling of the encrypted API session store. It is
never a personal Chrome profile, and the lock is released by the OS on a crash.
"""

import os
from pathlib import Path
import shutil
import socket
import threading
from uuid import uuid4

PROFILE_NAME = "wms-browser-profile"
_REVOKED = ".wms-browser-profile-revoked"
_guard = threading.Lock()
_active = set()


class ProfileBusy(ValueError):
    """Another login or browser still owns the app profile."""


def _profile_path(data_dir):
    root = Path(data_dir).resolve()
    profile = root / PROFILE_NAME
    if (
        profile.is_symlink()
        or getattr(profile, "is_junction", lambda: False)()
        or profile.resolve().parent != root
    ):
        raise ValueError("Hồ sơ WMS phải nằm trong thư mục dữ liệu riêng của DEM.")
    return profile


def has_profile(data_dir):
    """Whether a previous browser launch stored a reusable local profile."""
    profile = _profile_path(data_dir)
    return (
        not (profile.parent / _REVOKED).exists()
        and profile.is_dir()
        and (profile / "Local State").is_file()
    )


def is_revoked(data_dir):
    return (_profile_path(data_dir).parent / _REVOKED).exists()


def revocation_id(data_dir):
    marker = _profile_path(data_dir).parent / _REVOKED
    try:
        return marker.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def active_browser(profile):
    """Treat an old live debugger as busy, never attach to or stop it."""
    port_file = profile / "DevToolsActivePort"
    if port_file.is_symlink():
        raise ProfileBusy("Hồ sơ WMS chưa sẵn sàng. Đóng cửa sổ WMS của DEM rồi thử lại.")
    try:
        lines = port_file.read_text(encoding="utf-8").splitlines()
        port = int(lines[0])
        if not 1024 <= port <= 65535:
            return False
    except (OSError, ValueError, IndexError):
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


class ProfileLease:
    """Nonblocking thread/process lease shared by login, refresh and logout."""

    def __init__(self, data_dir):
        self.profile = _profile_path(data_dir)
        self._key = os.path.normcase(str(self.profile))
        self._file = None
        self._held = False

    def acquire(self):
        with _guard:
            if self._key in _active:
                raise ProfileBusy("DEM đang lấy phiên WMS. Chờ hoàn tất rồi thử lại.")
            _active.add(self._key)
            self._held = True
        try:
            self.profile.parent.mkdir(parents=True, exist_ok=True)
            lock_path = self.profile.parent / ".wms-browser-profile.lock"
            if lock_path.is_symlink() or lock_path.resolve().parent != self.profile.parent:
                raise ValueError("Đường dẫn khóa hồ sơ WMS không hợp lệ.")
            self._file = lock_path.open("a+b")
            if self._file.seek(0, 2) == 0:
                self._file.write(b"0")
                self._file.flush()
            self._file.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            if active_browser(self.profile):
                raise ProfileBusy("Cửa sổ WMS của DEM còn mở. Đóng cửa sổ đó rồi thử lại.")
            return self
        except OSError:
            self.close()
            raise ProfileBusy("Hồ sơ WMS đang được dùng. Chờ hoàn tất rồi thử lại.") from None
        except Exception:
            self.close()
            raise

    def close(self):
        try:
            if self._file is not None:
                self._file.close()
                self._file = None
        finally:
            if self._held:
                with _guard:
                    _active.discard(self._key)
                    self._held = False

    def prepare(self, *, allow_revoked=True):
        """Discard a previously logged-out profile under the exclusive lease."""
        if not self._held or self._file is None:
            raise RuntimeError("A profile lease is required.")
        marker = self.profile.parent / _REVOKED
        if marker.exists():
            if not allow_revoked:
                raise ProfileBusy("Hồ sơ WMS đã đăng xuất; cần đăng nhập lại.")
            _retire(self.profile)
            marker.unlink()
        self.profile.mkdir(parents=True, exist_ok=True)
        # Chrome must create a new endpoint for this exact owned launch.
        (self.profile / "DevToolsActivePort").unlink(missing_ok=True)
        return self.profile

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_):
        self.close()


def _retire(profile):
    if not profile.exists():
        return
    retired = profile.parent / (".wms-logged-out-" + uuid4().hex)
    if retired.resolve().parent != profile.parent:
        raise ValueError("Đường dẫn dọn hồ sơ WMS không hợp lệ.")
    try:
        profile.rename(retired)
    except OSError:
        raise ProfileBusy(
            "Chưa đóng được hồ sơ WMS. Đóng cửa sổ WMS của DEM rồi đăng xuất lại."
        ) from None
    # Both paths are verified direct children, and no live browser owns it.
    shutil.rmtree(retired, ignore_errors=True)


def clear_profile(data_dir):
    """Retire the logged-out profile before cleanup, so it cannot be reused.

    A failed cleanup leaves only a uniquely named quarantine directory; login
    always uses PROFILE_NAME. A live profile is never moved or force-closed.
    """
    profile = _profile_path(data_dir)
    profile.parent.mkdir(parents=True, exist_ok=True)
    marker = profile.parent / _REVOKED
    pending = profile.parent / (".wms-profile-revoke-" + uuid4().hex)
    try:
        pending.write_text(uuid4().hex + "\n", encoding="utf-8")
        os.replace(pending, marker)
    finally:
        pending.unlink(missing_ok=True)
    # The durable marker invalidates silent recovery even if a login is busy.
    with ProfileLease(data_dir) as lease:
        _retire(lease.profile)
