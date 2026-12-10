"""Bounded local performance records; no business data or credentials."""

from contextlib import contextmanager, closing
import ctypes
from ctypes import wintypes
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sqlite3
import threading
import time

_lock = threading.Lock()


def peak_memory_bytes():
    if os.name != "nt":
        return None

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t)
            for name in (
                "peak",
                "working",
                "paged_peak",
                "paged",
                "nonpaged_peak",
                "nonpaged",
                "pagefile",
                "pagefile_peak",
            )
        ]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    api = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    api.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    if api(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        return counters.peak
    return None


@contextmanager
def measure(data_dir, stage):
    start = time.perf_counter()
    ok = False
    try:
        yield
        ok = True
    finally:
        try:
            record = {
                "stage": stage,
                "seconds": round(time.perf_counter() - start, 6),
                "ok": ok,
                "process_peak_memory_bytes": peak_memory_bytes(),
                "time": time.time(),
            }
            db = Path(data_dir).resolve() / "bot.sqlite3"
            if db.is_file():
                try:
                    with closing(
                        sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.1)
                    ) as cx:
                        record["queue_pending"] = cx.execute(
                            "SELECT count(*) FROM seatalk_command_jobs WHERE state='pending'"
                        ).fetchone()[0]
                except sqlite3.Error:
                    record["queue_pending"] = None
            with _lock:
                handler = RotatingFileHandler(
                    Path(data_dir) / "performance.jsonl",
                    maxBytes=1024 * 1024,
                    backupCount=3,
                    encoding="utf-8",
                )
                try:
                    handler.emit(
                        logging.LogRecord(
                            "performance", logging.INFO, "", 0, json.dumps(record), (), None
                        )
                    )
                finally:
                    handler.close()
        except Exception:
            # Metrics must never change command outcomes.
            pass
