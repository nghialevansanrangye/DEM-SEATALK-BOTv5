"""Check the current native WMS session without Sheets, notifications or secrets."""

import copy
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import tempfile
import threading
import time

from . import wms_sessions
from .reconcile_bot import failure_detail

REPORT_FILE = "wms-diagnostic.json"
SOURCE_FILES = (
    "dem_bot/wms_manual.py",
    "dem_bot/direct_wms.py",
    "dem_bot/desktop.py",
    "dem_bot/wms_sessions.py",
    "dem_bot/wms_check.py",
    "dem_bot/reconcile_bot.py",
)


class _Cancelled(Exception):
    pass


def _build_id(root):
    digest = hashlib.sha256()
    for name in SOURCE_FILES:
        digest.update(name.encode("utf-8"))
        path = Path(root) / name
        try:
            if path.is_symlink():
                raise OSError()
            with path.open("rb") as source:
                content = source.read(256 * 1024 + 1)
            if len(content) > 256 * 1024:
                raise OSError()
            digest.update(content)
        except OSError:
            digest.update(b"unavailable")
    return digest.hexdigest()[:12]


def _error_metadata(error):
    """Allow only numeric codes and the fixed local switch reason vocabulary."""
    metadata = {}
    code = getattr(error, "code", None)
    if type(code) is int and 100 <= code <= 599:
        metadata["http"] = code
    if type(error) is ValueError:
        http = re.fullmatch(
            r"WMS từ chối HTTP ([1-5][0-9]{2})\. Đăng nhập hoặc chọn lại kho trong app\.",
            str(error),
        )
        if http:
            metadata["http"] = int(http[1])
        retcode = re.fullmatch(
            r"WMS chưa xác nhận phiên đăng nhập\. retcode=(-?[0-9]{1,10})", str(error)
        )
        if retcode:
            metadata["retcode"] = int(retcode[1])
    return metadata


class WmsCheck:
    def __init__(self, data_dir, owner, source_root, on_change=None):
        self.data_dir, self.owner = Path(data_dir), owner
        self.on_change = on_change or (lambda: None)
        self._state_lock = threading.Lock()
        self._lifecycle = threading.RLock()
        self._cancel = threading.Event()
        self._thread = None
        self._state = {
            "state": "idle",
            "ok": False,
            "build": _build_id(source_root),
            "checked_at": "",
            "results": [],
            "report_file": "",
            "note": "",
        }

    def status(self):
        with self._state_lock:
            return copy.deepcopy(self._state)

    def record_connection_failure(self, detail):
        if not isinstance(detail, str) or not detail:
            detail = "Kết nối WMS chưa hoàn tất; kiểm tra trạng thái API trong bot."
        results = [
            {
                "site": site,
                "ok": False,
                "stage": "direct_api",
                "probe_kind": "connection_handshake",
                "selected_before": "",
                "selected_after": "",
                "detail": detail,
                "elapsed_ms": 0,
            }
            for site in ("VNDB", "VNDL")
        ]
        self._update(
            state="finished",
            ok=False,
            checked_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            results=results,
            note="Chưa thể kiểm tra API kho vì kết nối phiên WMS chưa hoàn tất.",
            report_file="",
        )
        self._save()
        return self.status()

    def _update(self, **values):
        with self._state_lock:
            self._state.update(values)
        try:
            self.on_change()
        except Exception:
            pass

    def start(self, coordinator):
        with self._lifecycle:
            if self._thread is not None and self._thread.is_alive():
                return {"ok": True, "message": "Đang kiểm tra WMS trên phiên hiện tại."}
            if (
                coordinator is None
                or coordinator.closed.is_set()
                or coordinator.owner != self.owner
            ):
                return {"ok": False, "error": "Mở đăng nhập WMS và chờ tự kết nối trước."}
            self._cancel = threading.Event()
            self._update(
                state="running",
                ok=False,
                checked_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                results=[],
                report_file="",
                note="Đang kiểm tra phiên hiện tại, cookie hai kho và API tồn WMS.",
            )
            self._thread = threading.Thread(
                target=self._run,
                args=(coordinator, self._cancel),
                daemon=True,
                name="WMS-live-check",
            )
            self._thread.start()
        return {"ok": True, "message": "Đã bắt đầu kiểm tra WMS; kết quả hiện trong app."}

    def stop(self, timeout=0):
        with self._lifecycle:
            self._cancel.set()
            thread = self._thread
        if timeout and thread is not None and thread is not threading.current_thread():
            thread.join(min(max(timeout, 0), 2))
        return thread is None or not thread.is_alive()

    @staticmethod
    def _selected(coordinator):
        try:
            site = coordinator._context()[0]
            return site if site in ("VNDB", "VNDL") else ""
        except Exception:
            return ""

    def _check_site(self, coordinator, site, cancel):
        started = time.monotonic()
        result = {
            "site": site,
            "ok": False,
            "stage": "warehouse_scope",
            "probe_kind": "session_inventory_probe",
            "selected_before": "",
            "selected_after": "",
        }
        try:
            selected = coordinator._context()[0]
            result["selected_before"] = selected if selected in ("VNDB", "VNDL") else ""
            if cancel.is_set() or coordinator.closed.is_set():
                raise _Cancelled()
            with coordinator.scope(site):
                if cancel.is_set() or coordinator.closed.is_set():
                    raise _Cancelled()
                wms_sessions.credentials(site)
                if cancel.is_set() or coordinator.closed.is_set():
                    raise _Cancelled()
                result["stage"] = "inventory_api"
                proof = wms_sessions.probe_desktop(site, wms_sessions.desktop_opener(site))
                if cancel.is_set() or coordinator.closed.is_set():
                    raise _Cancelled()
                result.update(
                    ok=True,
                    retcode=proof["retcode"],
                    detail="Đã xác nhận API kiểm tra phiên WMS.",
                )
        except _Cancelled:
            raise
        except Exception as error:
            result.update(ok=False, detail=failure_detail("Phiên WMS", error))
            result.update(_error_metadata(error))
        finally:
            result["selected_after"] = self._selected(coordinator)
            result["elapsed_ms"] = max(0, round((time.monotonic() - started) * 1000))
        return result

    def _save(self):
        temporary = None
        try:
            if self.data_dir.is_symlink():
                raise OSError()
            self.data_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.data_dir,
                prefix=".wms-check-",
                suffix=".tmp",
                delete=False,
            ) as stream:
                temporary = Path(stream.name)
                report = self.status()
                report["report_file"] = REPORT_FILE
                json.dump(report, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            temporary.replace(self.data_dir / REPORT_FILE)
            self._update(report_file=REPORT_FILE)
        except (OSError, ValueError):
            self._update(note="Đã kiểm tra nhưng chưa lưu được tệp chẩn đoán trong thư mục data.")
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def _run(self, coordinator, cancel):
        acquired = False
        results = []
        cancelled = False
        failed = False
        token = wms_sessions.request_owner.set(self.owner)
        try:
            while not cancel.is_set() and not coordinator.closed.is_set():
                if coordinator.lock.acquire(timeout=0.1):
                    acquired = True
                    break
            if not acquired:
                raise _Cancelled()
            for site in ("VNDB", "VNDL"):
                if cancel.is_set() or coordinator.closed.is_set():
                    raise _Cancelled()
                results.append(self._check_site(coordinator, site, cancel))
                self._update(results=list(results))
        except _Cancelled:
            cancelled = True
        except Exception:
            failed = True
        finally:
            if acquired:
                coordinator.lock.release()
            wms_sessions.request_owner.reset(token)
            ok = len(results) == 2 and all(result["ok"] for result in results)
            if cancelled or cancel.is_set() or coordinator.closed.is_set():
                note = "Đã dừng kiểm tra WMS."
                ok = False
            elif failed:
                note = "Chưa hoàn tất kiểm tra WMS trên phiên hiện tại."
                ok = False
            else:
                note = "Đã kiểm tra WMS; xem kết quả từng kho bên dưới."
            self._update(state="finished", ok=ok, results=list(results), note=note)
            self._save()
