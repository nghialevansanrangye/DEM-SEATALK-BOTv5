"""Original desktop UI with direct HTTP WMS authentication and requests."""

import os
from pathlib import Path
import re
import sys
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta

from . import mail_report, wms_sessions, restart, seatalk
from .chrome_window import ChromeLauncher, ChromeWidgetWindow
from .direct_wms import DirectWms
from .remembered_wms import SessionStore
from .local_ui import API_METHODS
from .runtime import BotRuntime

ROOT = Path(__file__).resolve().parents[1]


class DesktopController:
    unified_workspace = True

    def __init__(self, runtime, launcher=None, *, window_factory=None, transport_factory=None):
        self.runtime = runtime
        from .settings import Settings

        self.settings = Settings(runtime.data_dir)
        self.launcher = launcher or ChromeLauncher()
        self._window_factory = window_factory or ChromeWidgetWindow
        self._transport_factory = transport_factory or DirectWms
        self._session_store = SessionStore(runtime.data_dir)
        self.main_window = self.bot_window = None
        self.qc_window = None
        self._transport = self._pending_transport = None
        self._wms_check = None
        self._connect_lock = threading.RLock()
        self._login_config = None
        self._window_lock = threading.RLock()
        self._check_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._stop = threading.Event()
        self._connection_thread = None
        self._browser_login_lock = threading.RLock()
        self._browser_login_thread = None
        self._browser_login_stop = None
        self._login_generation = 0
        self._login_source = "login"
        self._browser_login_silent = False
        self._auto_login_enabled = True
        self._recovery_after = 0.0
        self.closed = False
        self._login_state = "waiting"
        self._login_detail = "Bấm Đăng nhập WMS, rồi đăng nhập bằng tài khoản của bạn."
        self._session_notice_state = None
        self.runtime.access.window_title = "DEM Workspace - " + uuid.uuid4().hex[:12]
        self.runtime.access.bot_window_title = "DEM Bot - " + uuid.uuid4().hex[:12]
        self.runtime.access.api_handler = self.dispatch_api

    def dispatch_api(self, method, args):
        if self.closed:
            return {"ok": False, "error": "Bot đã đóng."}
        if method not in API_METHODS or not isinstance(args, list):
            return {"ok": False, "error": "Thao tác không hợp lệ."}
        handlers = {
            "login_wms": self.login_wms,
            "autologin_status": self.autologin_status,
            "save_autologin": self.save_autologin,
            "remove_autologin": self.remove_autologin,
            "import_wms_session": self.import_wms_session,
            "logout_wms": self.logout_wms,
            "check_wms": self.check_wms,
            "status": self.status,
            "application_info": self.application_info,
            "settings_status": self.settings.status,
            "save_sheet_sources": self.settings.save_sources,
            "configure_application": self.settings.start,
            "open_data_folder": self.open_data_folder,
            "execute": self.runtime.execute,
            "clear_conversation": lambda: self.runtime.clear_conversation(),
            "open_report": self.open_report,
            "open_workbench": self.open_workbench,
            "open_qc": self.open_qc,
            "close_qc": self.close_qc,
            "close_workbench": self.close_workbench,
            "quit_bot": self.quit_bot,
            "setup_api": self.setup_api,
            "get_email_recipients": self.get_email_recipients,
            "save_email_recipients": self.save_email_recipients,
            "mail_threads": self.mail_threads,
            "save_qc_scan_state": self.save_qc_scan_state,
            "arriving": self.arriving,
            "handover_draft": self.handover_draft,
        }
        try:
            return handlers[method](*args)
        except Exception:
            return {
                "ok": False,
                "error": "Chưa hoàn tất thao tác. Kiểm tra kết nối API WMS trong bot.",
            }

    def arriving(self, action, payload=None):
        return self.runtime.arriving(action, payload)

    def handover_draft(self, action, payload=None):
        from .handover_draft import request
        try:
            return request(self.runtime.data_dir, self.runtime.owner, action, payload)
        except mail_report.MailReportError as error:
            return {"ok": False, "message": str(error)}

    def mail_threads(self, action, payload=None):
        from . import mail_threads

        if not isinstance(payload, dict) or action not in ("list", "select"):
            return {"ok": False, "message": "Thao tác chọn luồng Gmail không hợp lệ."}
        try:
            args = (self.runtime.db, self.runtime.data_dir, self.runtime.owner)
            if action == "list":
                day = payload.get("day")
                if day is not None and (not isinstance(day, str) or len(day) > 10):
                    raise mail_report.MailReportError("Ngày không hợp lệ; dùng dd/mm/yyyy.")
                return mail_threads.list_choices(*args, day)
            return mail_threads.select_choice(*args, payload.get("choice"))
        except mail_report.MailReportError as error:
            return {"ok": False, "message": str(error)}

    def autologin_status(self):
        from . import wms_autologin

        saved = wms_autologin.load(self.runtime.data_dir)
        return {
            "ok": True,
            "configured": saved is not None,
            "username": saved.username if saved else "",
        }

    def save_autologin(self, username, password):
        from . import wms_autologin, wms_profile

        with self._connect_lock:
            transport = self._transport
            if transport is None or not transport.ready:
                return {"ok": False, "error": "Đăng nhập WMS một lần trước khi lưu tự đăng nhập."}
            if not wms_profile.has_profile(self.runtime.data_dir):
                return {
                    "ok": False,
                    "error": "Bấm Đăng nhập WMS một lần để tạo hồ sơ cho tự đăng nhập.",
                }
            try:
                wms_autologin.save(self.runtime.data_dir, transport.account, username, password)
            except wms_autologin.AutoLoginError as error:
                return {"ok": False, "error": str(error)}
        self._recovery_after = 0
        return {"ok": True, "message": "Đã lưu tự đăng nhập trên máy này."}

    def remove_autologin(self):
        from . import wms_autologin

        self._cancel_browser_login()
        wms_autologin.remove(self.runtime.data_dir)
        return {"ok": True, "message": "Đã xóa thông tin tự đăng nhập."}

    def save_qc_scan_state(self, payload):
        from . import ri_qc
        from .commands import CommandError

        try:
            return ri_qc.save_scan_state(
                self.runtime.db, self.runtime.owner, payload, actor="desktop"
            )
        except CommandError as error:
            return {"ok": False, "error": str(error), "code": error.code}

    def get_email_recipients(self):
        try:
            return mail_report.get_recipients(self.runtime.data_dir)
        except mail_report.MailReportError as error:
            return {"ok": False, "message": str(error)}

    def application_info(self):
        from .application import VERSION

        return {
            "ok": True,
            "name": "DEM Workspace",
            "version": VERSION,
            "data_directory": str(self.runtime.data_dir),
            "packaged": bool(getattr(sys, "frozen", False)),
            "wms_connected": bool(self._transport is not None and self._transport.ready),
        }

    def open_data_folder(self):
        os.startfile(str(self.runtime.data_dir))
        return {"ok": True}

    def save_email_recipients(self, recipients):
        try:
            return mail_report.save_recipients(self.runtime.data_dir, recipients)
        except mail_report.MailReportError as error:
            return {"ok": False, "message": str(error)}

    def create_ui(self):
        self.bot_window = self._window_factory(
            self.runtime.access.open_url("bot"),
            launcher=self.launcher,
            title=self.runtime.access.window_title,
            on_closed=self.stop,
        )
        self.bot_window.start()
        self.bot_window.set_state(True, True)
        return self.bot_window

    def open_workbench(self):
        with self._window_lock:
            if (
                not self.closed
                and self.bot_window is not None
                and getattr(self.bot_window, "running", True)
            ):
                self.bot_window.focus()
                return {"ok": True, "message": "Chọn DEM BF, QC hoặc Chat Bot trong DEM Workspace."}
            if self.closed:
                return {"ok": False, "error": "Bot đã đóng."}
            if self.main_window is not None:
                if getattr(self.main_window, "running", True):
                    self.main_window.focus()
                    return {"ok": True, "message": "DEM Workspace đang mở."}
                self.main_window = None
            title = "DEM Workspace - " + uuid.uuid4().hex[:12]
            self.runtime.access.window_title = title
            window = self._window_factory(
                self.runtime.access.open_url("workbench"),
                launcher=self.launcher,
                title=title,
                on_closed=lambda: self._workbench_closed(window),
            )
            self.main_window = window
            try:
                window.start()
                window.set_state(True, True)
            except Exception:
                if self.main_window is window:
                    self.main_window = None
                window.stop()
                raise
            return {"ok": True, "message": "Đã mở DEM Workspace."}

    def open_qc(self):
        with self._window_lock:
            if (
                not self.closed
                and self.bot_window is not None
                and getattr(self.bot_window, "running", True)
            ):
                self.bot_window.focus()
                return {"ok": True, "message": "Chọn QC trong DEM Workspace."}
            if self.closed:
                return {"ok": False, "error": "Bot đã đóng."}
            if self.qc_window is not None and getattr(self.qc_window, "running", True):
                self.qc_window.focus()
                return {"ok": True}
            self.runtime.access.qc_window_title = "DEM QC - " + uuid.uuid4().hex[:12]
            window = self._window_factory(
                self.runtime.access.open_url("qc"),
                launcher=self.launcher,
                title=self.runtime.access.qc_window_title,
                on_closed=lambda: self._qc_closed(window),
            )
            self.qc_window = window
            try:
                window.start()
                window.set_state(True, True)
            except Exception:
                self._qc_closed(window)
                window.stop()
                raise
            return {"ok": True}

    def _qc_closed(self, window):
        with self._window_lock:
            if self.qc_window is window:
                self.qc_window = None

    def close_qc(self):
        with self._window_lock:
            window, self.qc_window = self.qc_window, None
        if window is not None:
            timer = threading.Timer(0.15, window.stop)
            timer.daemon = True
            timer.start()
        return {"ok": True}

    def _workbench_closed(self, window):
        with self._window_lock:
            if self.main_window is window:
                self.main_window = None

    def close_workbench(self):
        return self.quit_bot()

    def start(self):
        wms_sessions.register_session_initializer(self.runtime.owner, self.ensure_wms)
        self.runtime.start()
        self.create_ui()
        self._connection_thread = threading.Thread(
            target=self._connection_loop, daemon=True, name="WMS-direct-login"
        )
        self._connection_thread.start()
        return self

    def _connection_loop(self):
        result = self.connect_wms(wait=True, only_if_missing=True)
        if result.get("code") == "login_required":
            self._schedule_session_recovery()
        next_check = time.monotonic() + 300
        while not self._stop.wait(1):
            transport = self._transport
            event = getattr(transport, "recovery_needed", None)
            urgent = isinstance(event, threading.Event) and event.is_set()
            if urgent or time.monotonic() >= next_check:
                if urgent:
                    event.clear()
                outcome = self._maintain_wms(force=urgent)
                next_check = time.monotonic() + (300 if outcome == "healthy" else 60)
                if self._transport is not None:
                    self._transport.checkpoint()

    @staticmethod
    def _session_health(transport, *, force=False):
        method = getattr(type(transport), "revalidate_session", None)
        if callable(method):
            return transport.revalidate_session(**({"cooldown": 0} if force else {})).status
        # Legacy transports: an inconclusive retry must never become logout.
        try:
            wms_sessions.probe_desktop(transport.site, transport)
            return "healthy"
        except Exception as error:
            if not wms_sessions.authentication_expired(error):
                return "unavailable"
        if transport.refresh_session():
            return "healthy"
        try:
            wms_sessions.probe_desktop(transport.site, transport)
            return "healthy"
        except Exception as error:
            return "auth_required" if wms_sessions.authentication_expired(error) else "unavailable"

    def _session_notice(self, state):
        if self.closed or self._session_notice_state == state:
            return
        self._session_notice_state = state
        when = datetime.now(timezone(timedelta(hours=7))).strftime("%H:%M:%S %d/%m/%Y")
        detail = (
            "Đã kiểm tra lại và xác nhận phiên WMS."
            if state.startswith("renewed")
            else "WMS chưa chấp nhận phiên. Bấm Đăng nhập WMS trong bot."
        )
        site = state.partition(":")[2]
        if site in ("VNDB", "VNDL"):
            detail = site + ": " + detail
        try:
            seatalk.send_notification(
                self.runtime.data_dir, "PHIÊN ĐĂNG NHẬP WMS", f"Thời gian: {when}\n{detail}"
            )
        except Exception:
            pass

    def _maintain_wms(self, *, force=False):
        if self.closed or not self._connect_lock.acquire(blocking=False):
            return "busy"
        transport = self._transport
        locked = False
        expired = []
        outcomes = []
        try:
            if transport is None:
                return "busy"
            locked = transport.lock.acquire(blocking=False)
            active = getattr(transport, "_active_scopes", 0)
            if not locked or (type(active) is int and active > 0):
                return "busy"
            children = getattr(transport, "_site_transports", None)
            entries = (
                dict(children)
                if isinstance(children, dict) and children
                else {transport.site: transport}
            )
            for site, child in entries.items():
                child_locked = child is transport or child.lock.acquire(blocking=False)
                if not child_locked:
                    outcomes.append("deferred")
                    continue
                try:
                    was_ready = child.ready
                    state = self._session_health(child, force=force)
                    outcomes.append(state)
                    if state == "auth_required":
                        child._ready = False
                        wms_sessions.detach_desktop(child)
                        expired.append(site)
                    elif state == "healthy":
                        child._ready = True
                        if not was_ready:
                            wms_sessions.connect_desktop(
                                self.runtime.owner,
                                site,
                                child.cookies(),
                                "DEM-Direct-API",
                                child,
                                verified=True,
                            )
                finally:
                    if child is not transport:
                        child.lock.release()
            # Keep invalid children available for future checks/recovery. Do not
            # erase the other warehouse or forget the failed warehouse entirely.
            transport._ready = any(child.ready for child in entries.values())
        finally:
            if locked:
                transport.lock.release()
            self._connect_lock.release()
        if expired:
            if self._schedule_session_recovery(expired):
                return "recovering"
            self._login_detail = (
                ", ".join(expired) + ": WMS yêu cầu xác nhận đăng nhập. Bấm Đăng nhập WMS."
            )
            return "login_required"
        return (
            "unavailable"
            if "unavailable" in outcomes
            else "deferred" if "deferred" in outcomes else "healthy"
        )

    def _schedule_session_recovery(self, sites=None):
        from . import wms_profile

        with self._browser_login_lock:
            if self.closed or not self._auto_login_enabled:
                return False
            if self._browser_login_thread is not None and self._browser_login_thread.is_alive():
                return True
            if time.monotonic() < self._recovery_after or not wms_profile.has_profile(
                self.runtime.data_dir
            ):
                return False
            saved = self._session_store.load() or {}
            transport = self._transport
            account = transport.account if transport is not None else saved.get("account")
            if not isinstance(account, str) or not account.isdigit():
                return False
            self._recovery_after = time.monotonic() + 60
            self._login_generation += 1
            self._browser_login_stop = threading.Event()
            attempt = (self._login_generation, self._browser_login_stop)
            self._browser_login_silent = True
            self._login_state = "checking"
            self._login_detail = "Đang tự khôi phục phiên WMS; các đơn đang chờ được giữ nguyên."
            self._browser_login_thread = threading.Thread(
                target=self._recover_session_worker,
                args=(attempt, account, tuple(sites or ())),
                daemon=True,
                name="WMS-session-recovery",
            )
            self._browser_login_thread.start()
            return True

    def _recover_session_worker(self, attempt, account, sites):
        from . import wms_login, wms_autologin

        try:
            try:
                credentials = wms_autologin.load(self.runtime.data_dir, account)
            except wms_autologin.AutoLoginError:
                credentials = None  # Preserve profile-only recovery when the vault is unavailable.
            # Only the coordinator lock is held across browser capture: new
            # warehouse scopes wait, existing scopes must finish first.
            while self._login_current(attempt):
                if not self._connect_lock.acquire(blocking=False):
                    if attempt[1].wait(0.5):
                        return
                    continue
                transport = self._transport
                locked = transport is None or transport.lock.acquire(blocking=False)
                try:
                    active = getattr(transport, "_active_scopes", 0)
                    if not locked or (type(active) is int and active > 0):
                        continue
                    if not self._login_current(attempt):
                        return
                    payload = wms_login.login(
                        self.runtime.data_dir,
                        stop_event=attempt[1],
                        progress=lambda _message: None,
                        silent=True,
                        expected_account=account,
                        requested_sites=sites or None,
                        timeout=90 if credentials else 45,
                        **({"credentials": credentials} if credentials else {}),
                    )
                    if not self._login_current(attempt):
                        return
                    if transport is None:
                        self._login_config = payload
                        try:
                            result = self.connect_wms(login_attempt=attempt)
                        finally:
                            self._login_config = None
                        if not result.get("ok"):
                            raise wms_login.LoginError("Chưa xác nhận được phiên vừa khôi phục.")
                    else:
                        configs = payload.get("warehouse_sessions", {})
                        if not configs or (sites and set(configs) != set(sites)):
                            raise wms_login.LoginError("Chưa xác nhận đủ phiên kho cần phục hồi.")
                        for site, config in configs.items():
                            if not self._login_current(attempt):
                                return
                            if not transport.install_warehouse_session(
                                site,
                                config,
                                expected_account=account,
                                cancelled=lambda: not self._login_current(attempt),
                                commit_lock=self._browser_login_lock,
                            ):
                                raise wms_login.LoginError(
                                    "Đang có tác vụ WMS; phiên mới sẽ được thử lại sau."
                                )
                        with self._browser_login_lock:
                            if not self._login_current(attempt):
                                return
                            wms_sessions.register_warehouse_session(self.runtime.owner, transport)
                            transport.checkpoint()
                    with self._browser_login_lock:
                        if self._login_current(attempt):
                            self._login_state = "connected"
                            self._login_detail = (
                                "Đã tự khôi phục phiên WMS. Có thể tiếp tục các đơn đang chờ."
                            )
                            event = getattr(self._transport, "recovery_needed", None)
                            if isinstance(event, threading.Event):
                                event.clear()
                    return
                finally:
                    if transport is not None and locked:
                        transport.lock.release()
                    self._connect_lock.release()
                    if self._login_current(attempt) and (
                        not locked or (type(active) is int and active > 0)
                    ):
                        attempt[1].wait(0.5)
        except Exception:
            with self._browser_login_lock:
                if self._login_current(attempt):
                    self._login_state = "error"
                    self._login_detail = "Chưa tự khôi phục được phiên WMS. Các đơn được giữ nguyên; bấm Đăng nhập WMS nếu cần tiếp tục ngay."
                    self._recovery_after = time.monotonic() + 900
        finally:
            with self._browser_login_lock:
                if self._login_current(attempt):
                    self._browser_login_silent = False

    def ensure_wms(self):
        result = self.connect_wms(wait=True, only_if_missing=True)
        outcome = ""
        if result.get("ok"):
            outcome = self._maintain_wms(force=True)
        event = getattr(self._transport, "recovery_needed", None)
        children = getattr(self._transport, "_site_transports", {})
        missing = isinstance(children, dict) and any(not c.ready for c in children.values())
        if (
            not result.get("ok")
            or outcome in ("recovering", "login_required")
            or self._login_state == "checking"
            or missing
            or (isinstance(event, threading.Event) and event.is_set())
            or (self._transport is not None and not self._transport.ready)
        ):
            if self._schedule_session_recovery():
                worker = self._browser_login_thread
                deadline = time.monotonic() + 100
                while worker is not None and worker.is_alive() and time.monotonic() < deadline:
                    if self.closed or self._stop.wait(0.2):
                        raise ValueError("Bot đã dừng khi khôi phục phiên WMS.")
                if self._login_state == "connected":
                    return
            raise ValueError(
                "Bot chưa tự lấy được phiên WMS. Kiểm tra tài khoản tự đăng nhập trong Cài đặt DEM."
            )

    def connect_wms(self, *, wait=False, only_if_missing=False, login_attempt=None):
        from . import wms_profile

        if self.closed:
            return {"ok": False, "error": "Bot đã đóng."}
        if not self._connect_lock.acquire(blocking=wait):
            return {"ok": False, "code": "connection_busy", "error": "Đang kết nối API WMS."}
        previous = self._transport
        locked = False
        try:
            if self.closed:
                return {"ok": False, "error": "Bot đã đóng."}
            if self._login_config is None and not self._auto_login_enabled:
                return {
                    "ok": False,
                    "code": "login_required",
                    "error": "Đã đăng xuất WMS. Bấm Đăng nhập WMS để kết nối.",
                }
            if only_if_missing and previous is not None and previous.ready:
                return {"ok": True}
            if self._login_config is None:
                saved = self._session_store.load()
                if saved is not None and saved.get(
                    "profile_revocation", ""
                ) != wms_profile.revocation_id(self.runtime.data_dir):
                    return {
                        "ok": False,
                        "code": "login_required",
                        "error": "Phiên đã được đăng xuất. Bấm Đăng nhập WMS để kết nối.",
                    }
                if saved is None:
                    self._login_state = "waiting"
                    self._login_detail = "Bấm Đăng nhập WMS để kết nối. App sẽ tự dùng lại phiên đã lưu ở lần mở sau."
                    return {
                        "ok": False,
                        "code": "login_required",
                        "error": "Bấm Đăng nhập WMS để kết nối.",
                    }
            else:
                saved = None
            browser_sites = (
                set(self._login_config.get("warehouse_sessions", {}))
                if login_attempt is not None and isinstance(self._login_config, dict)
                else set()
            )
            if previous is not None:
                locked = previous.lock.acquire(blocking=False)
                if not locked:
                    return {
                        "ok": False,
                        "code": "connection_busy",
                        "error": "Đang đọc WMS; chờ tác vụ hoàn tất.",
                    }
                active = getattr(previous, "_active_scopes", 0)
                if type(active) is int and active > 0:
                    return {
                        "ok": False,
                        "code": "connection_busy",
                        "error": "Đang đọc WMS; chờ tác vụ hoàn tất.",
                    }
            self._login_state = "checking"
            self._login_detail = "Đang đăng nhập và xác nhận API WMS."
            candidate = self._transport_factory(
                self.runtime.owner, self._consume_login, self.runtime.max_bytes
            )
            self._pending_transport = candidate
            # Do not persist a browser result until its login attempt commits.
            candidate.remember = self._session_store.save if login_attempt is None else None
            if saved is None and previous is not None:
                preserve = getattr(candidate, "preserve_verified_from", None)
                if callable(preserve):
                    preserve(previous)
            result = candidate.restore(saved) if saved is not None else candidate.connect()
            site_transports = getattr(candidate, "_site_transports", None)
            verified = (
                sorted(site_transports) if isinstance(site_transports, dict) else [result["site"]]
            )
            if browser_sites == {"VNDL", "VNDB"} and set(verified) != browser_sites:
                raise ValueError("Chưa xác nhận đủ hai phiên kho sau khi đăng nhập WMS.")
            missing = sorted({"VNDL", "VNDB"} - set(verified))
            connected_detail = (
                "Đã kết nối "
                + ", ".join(verified)
                + "."
                + (
                    " Chưa xác nhận " + ", ".join(missing) + "; WMS từ chối phiên kho này."
                    if missing
                    else ""
                )
            )
            with self._browser_login_lock:
                if self.closed or (
                    login_attempt is not None and not self._login_current(login_attempt)
                ):
                    candidate.close()
                    self._pending_transport = None
                    self._restore_previous_registration(previous)
                    if not self.closed:
                        self._login_state = (
                            "connected" if previous is not None and previous.ready else "waiting"
                        )
                        self._login_detail = "Đã hủy đăng nhập WMS."
                    return {
                        "ok": False,
                        "code": "login_cancelled",
                        "error": "Đã hủy đăng nhập WMS.",
                    }
                # _bind has already staged site registrations. Keep the old
                # coordinator and saved session recoverable until the final
                # coordinator registration also succeeds.
                wms_sessions.register_warehouse_session(self.runtime.owner, candidate)
                candidate._profile_revocation = wms_profile.revocation_id(self.runtime.data_dir)
                candidate.remember = self._session_store.save
                candidate.checkpoint()
                if previous is not None:
                    previous.close()
                self._transport, self._pending_transport = candidate, None
                self._login_state = "connected"
                self._login_detail = connected_detail
                self._auto_login_enabled = True
            if self._session_notice_state == "login_required":
                self._session_notice("renewed")
            return {
                "ok": True,
                "site": result["site"],
                "connected_sites": verified,
                "message": self._login_detail,
            }
        except Exception as error:
            candidate = self._pending_transport
            self._pending_transport = None
            if candidate is not None and candidate is not previous:
                candidate.close()
            if login_attempt is not None and not self._login_current(login_attempt):
                self._restore_previous_registration(previous)
                if not self.closed:
                    self._login_state = (
                        "connected" if previous is not None and previous.ready else "waiting"
                    )
                    self._login_detail = "Đã hủy đăng nhập WMS."
                return {"ok": False, "code": "login_cancelled", "error": "Đã hủy đăng nhập WMS."}
            # A rejected replacement is not a logout. Keep the verified
            # transport and its registry for every existing feature.
            if previous is not None and previous.ready:
                self._transport = previous
                self._restore_previous_registration(previous)
                self._login_state = "connected"
                self._login_detail = (
                    "Chưa kết nối được phiên mới. Phiên WMS hiện tại được giữ nguyên."
                )
            else:
                self._disconnect_transport()
                self._login_state = "error"
                self._login_detail = "Chưa kết nối được API WMS. Kiểm tra mạng rồi thử kết nối lại; chưa xác định phiên hết hạn."
                if wms_sessions.authentication_expired(error):
                    self._login_detail = "Phiên WMS đã hết hạn. Bấm Đăng nhập WMS trong bot."
                    self._session_notice("login_required")
                    return {"ok": False, "code": "login_required", "error": self._login_detail}
            return {"ok": False, "code": "wms_connection_failed", "error": self._login_detail}
        finally:
            if locked:
                previous.lock.release()
            self._connect_lock.release()

    def login_wms(self):
        with self._browser_login_lock:
            if self.closed:
                return {"ok": False, "error": "Bot đã đóng."}
            if self._browser_login_thread is not None and self._browser_login_thread.is_alive():
                return {"ok": True, "message": self._login_detail}
            self._login_generation += 1
            self._auto_login_enabled = True
            self._browser_login_silent = False
            self._browser_login_stop = threading.Event()
            attempt = (self._login_generation, self._browser_login_stop)
            self._login_state = "opening"
            self._login_detail = "Đang mở WMS. Đăng nhập bằng tài khoản của bạn trong cửa sổ mới."
            self._browser_login_thread = threading.Thread(
                target=self._browser_login_worker,
                args=(attempt,),
                daemon=True,
                name="WMS-browser-login",
            )
            self._browser_login_thread.start()
            return {"ok": True, "message": self._login_detail}

    def _login_current(self, attempt):
        generation, stop_event = attempt
        return not self.closed and generation == self._login_generation and not stop_event.is_set()

    def _cancel_browser_login(self):
        with self._browser_login_lock:
            running = (
                self._browser_login_thread is not None and self._browser_login_thread.is_alive()
            )
            self._login_generation += 1
            if self._browser_login_stop is not None:
                self._browser_login_stop.set()
            if running and not self.closed:
                self._login_state = (
                    "connected"
                    if self._transport is not None and self._transport.ready
                    else "waiting"
                )
                self._login_detail = "Đã hủy đăng nhập WMS."

    def _restore_previous_registration(self, previous):
        if previous is None or not previous.ready or self.closed:
            return
        children = getattr(previous, "_site_transports", None)
        if isinstance(children, dict) and children:
            wms_sessions.connect_verified_desktops(self.runtime.owner, children, "DEM-Direct-API")
        wms_sessions.register_warehouse_session(self.runtime.owner, previous)

    def _browser_login_worker(self, attempt):
        from . import wms_login

        def progress(message):
            with self._browser_login_lock:
                if self._login_current(attempt):
                    self._login_detail = message

        try:
            payload = wms_login.login(
                self.runtime.data_dir, stop_event=attempt[1], progress=progress
            )
            while self._login_current(attempt):
                result = {"ok": False, "code": "connection_busy"}
                if self._connect_lock.acquire(blocking=False):
                    try:
                        if not self._login_current(attempt):
                            return
                        previous_config = self._login_config
                        self._login_config = payload
                        try:
                            result = self.connect_wms(login_attempt=attempt)
                        finally:
                            self._login_config = (
                                previous_config if self._login_current(attempt) else None
                            )
                        if result.get("ok"):
                            self._login_config = None
                            self._login_source = "login"
                    finally:
                        self._connect_lock.release()
                if result.get("code") != "connection_busy":
                    return
                progress(
                    "Đã đăng nhập. Đang chờ tác vụ WMS hiện tại hoàn tất để kết nối phiên mới."
                )
                if attempt[1].wait(0.5):
                    return
        except Exception as error:
            with self._browser_login_lock:
                if not self._login_current(attempt):
                    return
                self._login_state = "error"
                self._login_detail = (
                    str(error)
                    if isinstance(error, wms_login.LoginError)
                    else "Chưa đăng nhập được WMS. Bấm Đăng nhập WMS để thử lại."
                )
                if self._transport is not None and self._transport.ready:
                    self._login_detail += " Phiên WMS hiện tại được giữ nguyên."

    def _consume_login(self):
        config, self._login_config = self._login_config, None
        if config is None:
            raise ValueError("Phiên hết hạn. Đăng nhập lại WMS.")
        return config

    def logout_wms(self):
        from . import wms_profile, wms_autologin

        self._cancel_browser_login()
        self._auto_login_enabled = False
        try:
            wms_autologin.remove(self.runtime.data_dir)
        except wms_autologin.AutoLoginError:
            return {
                "ok": False,
                "error": "Chưa xóa được thông tin tự đăng nhập; hãy thử đăng xuất lại.",
            }
        try:
            wms_profile.clear_profile(self.runtime.data_dir)
        except wms_profile.ProfileBusy:
            pass  # Revocation is durable; the owned browser is still closing.
        if not self._connect_lock.acquire(blocking=False):
            return {"ok": False, "error": "Đang kết nối WMS, vui lòng chờ."}
        transport = self._transport
        locked = False
        try:
            if transport is not None:
                locked = transport.lock.acquire(blocking=False)
                if not locked:
                    return {
                        "ok": False,
                        "error": "Dừng tác vụ WMS và chờ hoàn tất trước khi đăng xuất.",
                    }
                active = getattr(transport, "_active_scopes", 0)
                if type(active) is int and active > 0:
                    return {
                        "ok": False,
                        "code": "connection_busy",
                        "error": "Dừng tác vụ WMS và chờ hoàn tất trước khi đăng xuất.",
                    }
            self._login_config = None
            self._disconnect_transport()
            self._session_store.clear()
            self._login_state = "waiting"
            self._login_detail = "Đã đăng xuất. Nhập tài khoản của bạn để tiếp tục."
            return {"ok": True, "message": self._login_detail}
        finally:
            if locked:
                transport.lock.release()
            self._connect_lock.release()

    def import_wms_session(self, text):
        from .wms_manual import parse_session

        try:
            config = parse_session(text)
        except ValueError as error:
            return {"ok": False, "error": str(error)}
        if self._browser_login_thread is not None and self._browser_login_thread.is_alive():
            return {
                "ok": False,
                "error": "Đang đăng nhập WMS. Hoàn tất hoặc hủy đăng nhập trước khi kết nối thủ công.",
            }
        with self._connect_lock:
            previous_config = self._login_config
            self._login_config = config
            result = self.connect_wms()
            if result.get("ok"):
                self._login_source = "manual"
                result["message"] += " Đã lưu phiên trên máy."
            else:
                self._login_config = previous_config
            return result

    def setup_api(self):
        return self.login_wms()

    def status(self):
        result = dict(self.runtime.status())
        connected = self._transport is not None and self._transport.ready
        detail = self._login_detail
        browser_open = (
            self._browser_login_thread is not None and self._browser_login_thread.is_alive()
        )
        site_transports = getattr(self._transport, "_site_transports", None)
        if (
            connected
            and not browser_open
            and self._login_state == "connected"
            and detail.startswith("Đã kết nối ")
            and (not isinstance(site_transports, dict) or set(site_transports) == {"VNDB", "VNDL"})
        ):
            detail = "Đã kết nối WMS qua API trực tiếp; cookie riêng cho VNDB/VNDL."
        result["connection"] = {"connected": connected, "detail": detail, "mode": "direct"}
        result["connection"]["cookie_source"] = "login" if browser_open else self._login_source
        result["connection"]["browser_open"] = browser_open
        result["login"] = {
            "state": self._login_state if browser_open or not connected else "connected",
            "detail": detail,
            "hidden": browser_open and self._browser_login_silent,
        }
        result["wms_check"] = (
            self._wms_check.status()
            if self._wms_check is not None
            else {"state": "idle", "build": "", "results": [], "report_file": ""}
        )
        return result

    def check_wms(self):
        with self._check_lock:
            if self.closed:
                return {"ok": False, "error": "Bot đã đóng."}
            if self._transport is None or not self._transport.ready:
                result = self.connect_wms()
                if not result.get("ok"):
                    return result
            return self._ensure_wms_check().start(self._transport)

    def _ensure_wms_check(self):
        if self._wms_check is None:
            from .wms_check import WmsCheck

            self._wms_check = WmsCheck(self.runtime.data_dir, self.runtime.owner, ROOT)
        return self._wms_check

    def _disconnect_transport(self):
        transports = (self._transport, self._pending_transport)
        self._transport = self._pending_transport = None
        seen = set()
        for transport in transports:
            if transport is not None and id(transport) not in seen:
                seen.add(id(transport))
                transport.close()

    def open_report(self, filename):
        if self.closed:
            return {"ok": False, "error": "Bot đã đóng."}
        if not isinstance(filename, str) or not re.fullmatch(
            r"(?:VNDB|VNDL|VNDB-VNDL|VNDL-VNDB)-[0-9a-f]{32}\.csv", filename
        ):
            return {"ok": False, "error": "Tên báo cáo không hợp lệ."}
        directory = self.runtime.data_dir / "reports"
        path = directory / filename
        if (
            directory.is_symlink()
            or directory.resolve().parent != self.runtime.data_dir.resolve()
            or path.is_symlink()
            or path.resolve().parent != directory.resolve()
            or not path.is_file()
        ):
            return {"ok": False, "error": "Không tìm thấy báo cáo trong thư mục dữ liệu bot."}
        opener = getattr(os, "startfile", None)
        if opener is None:
            return {"ok": False, "error": "Mở báo cáo trên Windows."}
        opener(str(path.resolve()))
        return {"ok": True, "message": "Đã mở báo cáo CSV."}

    def quit_bot(self):
        timer = threading.Timer(0.1, self.stop)
        timer.daemon = True
        timer.start()
        return {"ok": True, "message": "Đang thoát bot."}

    def stop(self):
        with self._close_lock:
            if self.closed:
                return
            with self._browser_login_lock:
                self.closed = True
                self._stop.set()
                self._login_config = None
                self._cancel_browser_login()
        wms_sessions.unregister_session_initializer(self.runtime.owner, self.ensure_wms)
        with self._check_lock:
            if self._wms_check is not None:
                self._wms_check.stop()
        try:
            self.runtime.stop()
        finally:
            if self._transport is not None:
                self._transport.checkpoint()
            self._disconnect_transport()
            windows = (self.main_window, self.bot_window, self.qc_window)
            self.qc_window = None
            self.main_window = self.bot_window = None
            for window in windows:
                if window is not None:
                    window.stop()


def run_desktop(runtime=None, launcher=None):
    runtime = runtime or BotRuntime(ROOT)
    controller = None
    try:
        controller = DesktopController(runtime, launcher)
        restart.register(controller.quit_bot)
        controller.start()
        bot_window = controller.bot_window
        bot_window.wait()
        if bot_window.error:
            raise RuntimeError("Không mở được cửa sổ bot trong Chrome.")
    finally:
        if controller is None:
            runtime.stop()
        else:
            controller.stop()
    restart.relaunch(runtime)


def main():
    if os.name != "nt":
        raise SystemExit("Bot desktop dùng Windows và Google Chrome.")
    try:
        run_desktop()
    except Exception:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "Không mở được bot",
            "Cần Google Chrome trên Windows. Đóng bản bot cũ trước khi mở lại; giữ nguyên thư mục data.",
        )
        root.destroy()
        raise SystemExit(1) from None
