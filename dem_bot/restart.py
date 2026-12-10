"""Restart the local desktop only after the command reply has been delivered."""

import os
from pathlib import Path
import sys
import threading

_callback = None
_requested = threading.Event()


def register(callback):
    global _callback
    _callback = callback
    _requested.clear()


def prepare():
    if _callback is None:
        return {
            "ok": False,
            "message": "Lệnh cập nhật bot chỉ dùng trên máy đang chạy DEM Desktop.",
        }
    # Reject syntax errors before stopping the working process. No code is executed.
    root = Path(__file__).resolve().parents[1]
    for package in (root / "dem_bot", root / "dem_tool"):
        for path in package.rglob("*.py"):
            compile(path.read_bytes(), str(path), "exec")
    return {
        "ok": True,
        "message": "Đã nhận lệnh cập nhật bot. Bot sẽ khởi động lại để nạp code hiện có trên máy; kết nối SeaTalk sẽ tạm ngắt trong lúc mở lại.",
    }


def commit():
    if _callback is not None and not _requested.is_set():
        _requested.set()
        _callback()


def relaunch(runtime):
    if not _requested.is_set():
        return
    # Let an in-flight worker finish before replacing the process.
    for component in (runtime.receiver, runtime.worker):
        thread = getattr(component, "thread", None)
        if thread is not None and thread is not threading.current_thread():
            thread.join()
    root = Path(__file__).resolve().parents[1]
    args = (
        [sys.executable]
        if getattr(sys, "frozen", False)
        else [sys.executable, str(root / "app.py")]
    )
    os.execv(sys.executable, args)
