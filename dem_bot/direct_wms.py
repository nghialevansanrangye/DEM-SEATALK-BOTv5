"""Direct WMS HTTP session imported from completed Chrome login."""

import base64
import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import io
from email.message import Message
import json
import re
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit

import requests

from . import report_protocol, wms_sessions
from .wms_identity import LOGIN_INFO_PATH, allowed_sites

BASE = wms_sessions.BASE
READ_PATHS = {
    wms_sessions.PATH,
    "/api/v2/apps/basic/sku/sku_detail",
    "/api/v2/apps/basic/supplier/search_supplier_sku",
}


class DirectWms:
    # Adapter protocol name retained for existing inventory/report callers.
    desktop_transport = True

    def __init__(self, owner, payload_loader, max_bytes=20 * 1024 * 1024, session_factory=None):
        self.owner, self.payload_loader, self.max_bytes = owner, payload_loader, max_bytes
        self.session_factory = session_factory or requests.Session
        self.session = self.session_factory()
        self._site_sessions = {}
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.recovery_needed = threading.Event()
        self._request_deadline = None
        self.site = self.account = ""
        self.allowed = set()
        self._ready = False
        self._last_refresh = float("-inf")
        self.remember = None
        self._scope_depth = 0
        self._qc_read_only = False
        self.user_agent = ""
        self._verified_sites = set()
        self._site_transports = {}
        self._parent = None
        self._preserved_account = ""
        self._preserved_jars = {}
        self._active_scopes = 0
        self._idle = threading.Condition(self.lock)
        self.session_verification = {}

    def checkpoint(self):
        # Serialize saving with logout/close so a late save cannot restore a
        # credential file after the user has explicitly signed out.
        with self.lock:
            if self.ready and self.remember is not None:
                try:
                    self.remember(self.snapshot())
                except OSError:
                    pass  # A storage failure must not interrupt an inventory write.

    def snapshot(self):
        with self.lock:
            return dict(
                version=1,
                profile_revocation=getattr(self, "_profile_revocation", ""),
                site=self.site,
                account=self.account,
                user_agent=self.user_agent,
                jars={
                    site: [
                        dict(
                            name=c.name,
                            value=c.value,
                            domain=c.domain,
                            path=c.path,
                            secure=c.secure,
                            expires=c.expires,
                        )
                        for c in session.cookies
                        if c.domain.lstrip(".") in ("ssc.shopee.vn", "wms.ssc.shopee.vn")
                    ]
                    for site, session in self._site_sessions.items()
                },
            )

    def preserve_verified_from(self, previous):
        """Carry only proven site sessions into a replacement login attempt."""
        if not isinstance(previous, DirectWms) or not previous.ready:
            return
        state = previous.snapshot()
        self._preserved_account = state["account"]
        self._preserved_jars = {
            site: state["jars"][site] for site in previous._verified_sites if site in state["jars"]
        }

    def restore(self, state):
        with self.lock:
            self.user_agent = self._valid_agent(state.get("user_agent", ""))
            if state.get("version") != 1 or state.get("site") not in ("VNDL", "VNDB"):
                raise ValueError("Phiên lưu không hợp lệ.")
            jars = state.get("jars", {})
            if not jars or set(jars) - {"VNDL", "VNDB"}:
                raise ValueError("Kho lưu không hợp lệ.")
            for site, cookies in jars.items():
                session = self.session_factory()
                self._site_sessions[site] = session
                for cookie in cookies:
                    session.cookies.set_cookie(requests.cookies.create_cookie(**cookie))
                actual, _, account = wms_sessions.cookie_context(cookies)
                if actual != site or account != state.get("account"):
                    raise ValueError("Phiên lưu không khớp kho hoặc tài khoản.")
            self.session.close()
            self.site, self.account = state["site"], state["account"]
            self.allowed = set(jars)
            self.session = self._site_sessions[self.site]
            self._verified_sites = set()
            self._site_transports = {}
            self._bind()  # Verify with a read before advertising a restored session.
            self._ready = True
            return dict(site=self.site, account=self.account)

    @property
    def ready(self):
        return self._ready and not self.closed.is_set()

    @property
    def parallel_sites(self):
        return self._parent is None and bool(self._site_transports)

    def _context(self):
        if not self.ready:
            raise ValueError("Chưa kết nối API WMS.")
        return wms_sessions.cookie_context(self.cookies())

    def _request(self, method, url, *, body=None, timeout=30, limit=None):
        # Inventory sometimes returns an isolated 403 with a still-valid session.
        # Retry this read once, never replay a QC/Judging/Receiving mutation.
        for attempt in range(2):
            try:
                return self._request_once(method, url, body=body, timeout=timeout, limit=limit)
            except HTTPError as error:
                if error.code == 401:
                    self.recovery_needed.set()
                if (
                    attempt
                    or error.code != 403
                    or method != "GET"
                    or body is not None
                    or urlsplit(url).hostname != "wms.ssc.shopee.vn"
                    or urlsplit(url).path != wms_sessions.PATH
                ):
                    raise
                error.close()
                if self.closed.wait(self._bounded_timeout(1)):
                    raise ValueError("Kết nối WMS đã đóng.") from None

    def _bounded_timeout(self, timeout):
        if self._request_deadline is None:
            return timeout
        remaining = self._request_deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Hết thời gian xác minh phiên WMS.")
        return min(timeout, remaining)

    def _request_once(self, method, url, *, body=None, timeout=30, limit=None):
        headers = {"Accept": "application/json"}
        request_body = {"json": body}
        if urlsplit(url).hostname == "wms.ssc.shopee.vn":
            headers["X-CCTV-Tenant-Id"] = "WMS"
            headers.update({"Origin": BASE, "Referer": BASE + "/v2/returninbound/qc"})
            if urlsplit(url).path.startswith("/api/apps/process/returninbound/arrival/"):
                headers["Referer"] = BASE + "/v2/returninbound/arrving"
            if self.user_agent:
                headers["User-Agent"] = self.user_agent
            cookie = requests.Request("GET", url).prepare()
            cookie.prepare_cookies(self.session.cookies)
            for part in cookie.headers.get("Cookie", "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == "csrftoken":
                    headers["X-CSRFToken"] = value
        try:
            with self.session.request(
                method,
                url,
                **request_body,
                headers=headers,
                timeout=self._bounded_timeout(timeout),
                allow_redirects=False,
                stream=True,
            ) as response:
                # A WMS login token may be bound to its selected warehouse.
                # requests.Session retains renewed cookies in this site's jar;
                # never copy them into another site's independently verified jar.
                if not 200 <= response.status_code < 300:
                    raise HTTPError(
                        BASE, response.status_code, "WMS HTTP rejected", Message(), None
                    )
                chunks, size = [], 0
                for chunk in response.iter_content(65536):
                    self._bounded_timeout(timeout)
                    size += len(chunk)
                    if size > (limit or self.max_bytes):
                        raise ValueError("Phản hồi WMS vượt giới hạn dung lượng.")
                    chunks.append(chunk)
                return b"".join(chunks)
        except requests.RequestException:
            raise ValueError("Không kết nối được API WMS. Kiểm tra mạng.") from None

    def _json(self, method, url, body=None):
        try:
            result = json.loads(
                self._request(method, url, body=body, limit=report_protocol.MAX_JSON_BYTES)
            )
            if not isinstance(result, dict):
                raise ValueError()
            if result.get("retcode") == -224011:
                self.recovery_needed.set()
            return result
        except (UnicodeError, json.JSONDecodeError):
            raise ValueError("API WMS không trả JSON hợp lệ.") from None

    def cookies(self):
        return [
            {"name": c.name, "value": c.value, "domain": c.domain, "path": c.path}
            for c in self.session.cookies
            if c.domain.lstrip(".") in ("wms.ssc.shopee.vn", "ssc.shopee.vn")
        ]

    def connect(self):
        """Commit a replacement only after its inventory probe succeeds."""
        with self.lock:
            previous = (
                self.session,
                self._site_sessions,
                self.site,
                self.account,
                self.allowed,
                self._ready,
                self.user_agent,
                self._verified_sites,
                self._site_transports,
            )
            try:
                result = self._connect_new()
            except Exception:
                retained = {id(previous[0]), *(id(s) for s in previous[1].values())}
                for session in {
                    id(s): s for s in [self.session, *self._site_sessions.values()]
                }.values():
                    if id(session) not in retained:
                        session.close()
                (
                    self.session,
                    self._site_sessions,
                    self.site,
                    self.account,
                    self.allowed,
                    self._ready,
                    self.user_agent,
                    self._verified_sites,
                    self._site_transports,
                ) = previous
                raise
            for session in {id(s): s for s in [previous[0], *previous[1].values()]}.values():
                session.close()
            return result

    def _connect_new(self):
        with self.lock:
            if self.closed.is_set():
                raise ValueError("Kết nối API đã đóng.")
            # Never replace a live session until Chrome supplied fresh cookies.
            config = self.payload_loader()
            self._ready = False
            # Registration is replaced by _bind only after the new session has
            # passed its probe. A failed candidate must not detach another
            # transport currently serving QC, DEM or the bot.
            self._site_sessions = {}
            self._verified_sites = set()
            self._site_transports = {}
            self.session = self.session_factory()
            return self._connect_browser(config)

    @staticmethod
    def _valid_agent(value):
        if not isinstance(value, str) or (
            value and not re.fullmatch(r"[\x20-\x7e]{1,1024}", value)
        ):
            raise ValueError("Thông tin trình duyệt không hợp lệ.")
        return value

    @staticmethod
    def _browser_records(config):
        if not isinstance(config, dict):
            raise ValueError("Phiên trình duyệt WMS không hợp lệ.")
        cookies = config.get("browser_cookies", [])
        site, _, account = wms_sessions.cookie_context(cookies)
        if not account.isdigit() or not any(
            c["name"] == "wms_user_skey" and c["value"] for c in cookies
        ):
            raise ValueError("Chrome chưa hoàn tất đăng nhập WMS.")
        for cookie in cookies:
            if cookie.get("domain", "").lstrip(".") not in ("ssc.shopee.vn", "wms.ssc.shopee.vn"):
                raise ValueError("Cookie không thuộc WMS.")
        return site, account, cookies

    @classmethod
    def _warehouse_browser_records(cls, site, config):
        actual, account, cookies = cls._browser_records(config)
        explicit_selector = any(
            record["name"] in wms_sessions._SELECTORS
            and record["value"] == site
            and wms_sessions.PATH.startswith(record.get("path", "/"))
            for record in cookies
        )
        if site not in ("VNDL", "VNDB") or actual != site or not explicit_selector:
            raise ValueError("Phiên trình duyệt không khớp kho WMS.")
        return account, cookies

    @classmethod
    def probe_browser_session(cls, site, config, *, session_factory=None, deadline=None):
        """Read-check a captured warehouse jar without registering a desktop."""
        account, cookies = cls._warehouse_browser_records(site, config)
        connection = cls("", lambda: None, session_factory=session_factory)
        connection._request_deadline = deadline
        try:
            connection.site, connection.account = site, account
            connection.user_agent = cls._valid_agent(config.get("user_agent", ""))
            for record in cookies:
                connection.session.cookies.set_cookie(requests.cookies.create_cookie(**record))
            # A valid cookie shape is not proof the server accepts this login.
            connection.probe_session(site)
            # Reads may rotate authentication/CSRF cookies. Return that updated
            # jar so the broker does not later revive the pre-probe snapshot.
            refreshed = {
                "browser_cookies": [
                    dict(
                        name=record.name,
                        value=record.value,
                        domain=record.domain,
                        path=record.path,
                        secure=record.secure,
                        expires=record.expires,
                    )
                    for record in connection.session.cookies
                    if record.domain.lstrip(".") in ("ssc.shopee.vn", "wms.ssc.shopee.vn")
                ],
                "user_agent": connection.user_agent,
            }
            refreshed_account, _ = cls._warehouse_browser_records(site, refreshed)
            if refreshed_account != account:
                raise ValueError("Tài khoản WMS đã đổi trong lúc xác nhận phiên.")
            return {"site": site, "account": account, "config": refreshed}
        finally:
            # This temporary reader never owns a registration, so do not call
            # close(), which also manages registered desktop lifetimes.
            connection.session.close()

    def _connect_browser(self, config):
        if isinstance(config, dict) and "warehouse_sessions" in config:
            return self._connect_warehouse_sessions(config["warehouse_sessions"])
        site, account, cookies = self._browser_records(config)
        if self.account and self.account != account:
            raise ValueError("Đăng xuất trước khi đổi tài khoản WMS.")
        self.user_agent = self._valid_agent(config.get("user_agent", ""))
        # Both supported warehouses are candidates, not a grant of access.
        # _bind verifies each warehouse against WMS before any operation.
        for target in ("VNDL", "VNDB"):
            session = self.session_factory()
            self._site_sessions[target] = session
            records = (
                self._preserved_jars[target]
                if target != site
                and self._preserved_account == account
                and target in self._preserved_jars
                else cookies
            )
            for record in records:
                cookie = requests.cookies.create_cookie(**record)
                if records is cookies and cookie.name in wms_sessions._SELECTORS:
                    cookie.value = target
                session.cookies.set_cookie(cookie)
            if not any(c.name in wms_sessions._SELECTORS for c in session.cookies):
                session.cookies.set(
                    "wms_setting_whs_v2", target, domain="wms.ssc.shopee.vn", path="/"
                )
        self.session.close()
        self.site, self.account = site, account
        self.allowed = set(self._site_sessions)
        self.session = self._site_sessions[site]
        self._bind()
        self._ready = True
        return {
            "site": self.site,
            "account": account,
            "connected_sites": sorted(self._verified_sites),
        }

    def _connect_warehouse_sessions(self, configs):
        """Use independently issued browser sessions without editing selectors."""
        if not isinstance(configs, dict) or not configs or set(configs) - {"VNDL", "VNDB"}:
            raise ValueError("Danh sách phiên kho WMS không hợp lệ.")
        records_by_site = {}
        agents = set()
        account = ""
        # Validate the complete bundle before any request or registration.
        for site, config in configs.items():
            identity, records = self._warehouse_browser_records(site, config)
            if account and account != identity:
                raise ValueError("Hai kho WMS phải thuộc cùng một tài khoản.")
            account = identity
            agents.add(self._valid_agent(config.get("user_agent", "")))
            records_by_site[site] = records
        if self.account and self.account != account:
            raise ValueError("Đăng xuất trước khi đổi tài khoản WMS.")
        # Both warehouse windows are launched by the same local browser. Avoid
        # silently sending one browser identity with another browser's token.
        if len(agents) != 1:
            raise ValueError("Hai phiên kho phải dùng cùng trình duyệt đăng nhập.")
        self.user_agent = agents.pop()
        if self._preserved_account == account:
            for site, records in self._preserved_jars.items():
                if site not in records_by_site:
                    actual, identity, _ = self._browser_records({"browser_cookies": records})
                    if actual == site and identity == account:
                        records_by_site[site] = records
        for site, records in records_by_site.items():
            session = self.session_factory()
            self._site_sessions[site] = session
            for record in records:
                session.cookies.set_cookie(requests.cookies.create_cookie(**record))
        self.session.close()
        self.site, self.account = next(iter(configs)), account
        self.allowed = set(records_by_site)
        self.session = self._site_sessions[self.site]
        self._bind()
        self._ready = True
        return {
            "site": self.site,
            "account": account,
            "connected_sites": sorted(self._verified_sites),
        }

    def _bind(self):
        if not self._verified_sites:
            # Separate jars and locks: neither request changes the other's warehouse.
            def verify(site):
                probe = copy.copy(self)
                probe.site = site
                probe.session = self._site_sessions[site]
                probe.lock = threading.RLock()
                probe._site_sessions = {}
                return wms_sessions.probe_desktop(site, probe)

            errors = {}
            proofs = {}
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = {site: pool.submit(verify, site) for site in self._site_sessions}
                for site, future in futures.items():
                    try:
                        proofs[site] = future.result()
                        self._verified_sites.add(site)
                    except Exception as error:
                        errors[site] = error
            if not self._verified_sites:
                raise errors[self.site]
            if self.site not in self._verified_sites:
                self.site = sorted(self._verified_sites)[0]
                self.session = self._site_sessions[self.site]
        if self.site not in self._verified_sites:
            wms_sessions.probe_desktop(self.site, self)
            self._verified_sites.add(self.site)
        if not self._site_transports:
            for site in self._verified_sites:
                child = copy.copy(self)
                child._parent = self
                child.site = site
                child.session = self._site_sessions[site]
                child.lock = threading.RLock()
                child._idle = threading.Condition(child.lock)
                child._active_scopes = 0
                child._scope_depth = 0
                child._site_transports = {}
                child.remember = None  # The parent saves both cookie jars together.
                child._ready = True
                child.session_verification = proofs.get(site, {})
                self._site_transports[site] = child
            wms_sessions.connect_verified_desktops(
                self.owner, self._site_transports, "DEM-Direct-API"
            )
        elif not wms_sessions.desktop_matches(
            self.owner, self.site, self._site_transports[self.site]
        ):
            child = self._site_transports[self.site]
            wms_sessions.connect_desktop(
                self.owner, self.site, child.cookies(), "DEM-Direct-API", child, verified=True
            )

    def probe_identity(self, site):
        """Read account/grants only; resource permissions do not define login health."""
        if site != self.site:
            raise ValueError("Phiên kiểm tra không khớp kho.")
        actual, _, account = wms_sessions.cookie_context(self.cookies())
        if actual != site or account != self.account:
            raise wms_sessions.WmsSessionError("Phiên WMS không khớp kho hoặc tài khoản.")
        # Cookie selectors are an input, never evidence of server permissions.
        # get_login_info is also used by the official browser-login flow.
        info = self._json("GET", BASE + LOGIN_INFO_PATH)
        if info.get("retcode") != 0:
            raise wms_sessions.WmsSessionError(
                "WMS chưa xác nhận phiên đăng nhập cho " + site + ".", retcode=info.get("retcode")
            )
        if site not in allowed_sites(info.get("data"), self.account):
            raise wms_sessions.WmsSessionError("Tài khoản WMS chưa có quyền kho " + site + ".")
        actual, _, account = wms_sessions.cookie_context(self.cookies())
        if actual != site or account != self.account:
            raise wms_sessions.WmsSessionError("Phiên WMS đã đổi kho hoặc tài khoản khi xác nhận.")
        return {
            "site": site,
            "retcode": 0,
            "account_verified": True,
            "warehouse_permission_verified": True,
        }

    def probe_session(self, site):
        self.probe_identity(site)

        # Inventory permission may differ from Report Center permission. Check
        # both read-only capabilities without treating a resource 403 as logout.
        now = int(time.time())
        report_ok = False
        try:
            result = self._json(
                "GET",
                BASE
                + "/api/v2/apps/basic/reportcenter/search_export_task?"
                + urlencode(
                    dict(pageno=1, count=1, is_myself=1, start_time=now - 86400, end_time=now)
                ),
            )
        except HTTPError as error:
            if error.code != 403:
                raise
            error.close()
        else:
            if result.get("retcode") != 0 or not isinstance(result.get("data"), dict):
                raise wms_sessions.WmsSessionError(
                    "WMS chưa xác nhận tác vụ báo cáo cho " + site + ".",
                    retcode=result.get("retcode"),
                )
            report_ok = True

        warehouse_verified = False
        try:
            # A broad one-row read can prove the actual returned warehouse;
            # the old hard-coded location usually returned an empty list.
            result = self._json(
                "GET",
                BASE
                + wms_sessions.PATH
                + "?"
                + urlencode(dict(count=1, pageno=1, include_batch="N")),
            )
        except HTTPError as error:
            if error.code != 403 or not report_ok:
                raise
            error.close()
        else:
            data = result.get("data")
            rows = data.get("list") if isinstance(data, dict) else None
            if (
                result.get("retcode") != 0
                or not isinstance(rows, list)
                or any(
                    not isinstance(row, dict) or (row.get("whs_id") or row.get("whs_code")) != site
                    for row in rows
                )
            ):
                raise wms_sessions.WmsSessionError(
                    "WMS chưa xác nhận kho " + site + ".", retcode=result.get("retcode")
                )
            warehouse_verified = bool(rows)
        actual, _, account = wms_sessions.cookie_context(self.cookies())
        if actual != site or account != self.account:
            raise wms_sessions.WmsSessionError("Phiên WMS đã đổi kho hoặc tài khoản khi xác nhận.")
        self.session_verification = {
            "site": site,
            "retcode": 0,
            "account_verified": True,
            "warehouse_permission_verified": True,
            "warehouse_context_verified": warehouse_verified,
        }
        return dict(self.session_verification)

    @contextmanager
    def scope(self, site):
        if self._parent is None and self._site_transports:
            with self.lock:
                if not self.ready or site not in self.allowed:
                    raise ValueError("Phiên WMS chưa sẵn sàng hoặc không có quyền kho yêu cầu.")
                child = self._site_transports.get(site)
                if child is None:
                    # A previously forbidden warehouse can be retried without
                    # disturbing the verified warehouse's requests or basket.
                    probe = copy.copy(self)
                    probe.site, probe.session = site, self._site_sessions[site]
                    probe._site_sessions = {}
                    wms_sessions.probe_desktop(site, probe)
                    child = copy.copy(self)
                    child._parent = self
                    child.site, child.session = site, self._site_sessions[site]
                    child.lock = threading.RLock()
                    child._idle = threading.Condition(child.lock)
                    child._active_scopes = child._scope_depth = 0
                    child._site_transports = {}
                    child.remember = None
                    child._ready = True
                    self._site_transports[site] = child
                    self._verified_sites.add(site)
                if not wms_sessions.desktop_matches(self.owner, site, child):
                    if not child.ready:
                        raise ValueError("Phiên kho WMS đang chờ phục hồi. Vui lòng thử lại sau.")
                    wms_sessions.connect_desktop(
                        self.owner, site, child.cookies(), "DEM-Direct-API", child, verified=True
                    )
                self._active_scopes += 1
            try:
                with child.scope(site):
                    yield
            finally:
                with self.lock:
                    self._active_scopes -= 1
                    self._idle.notify_all()
                self.checkpoint()
            return
        with self.lock:
            if not self.ready:
                raise ValueError("Phiên WMS chưa sẵn sàng. Hoàn tất đăng nhập trong Chrome.")
            if site not in self.allowed:
                raise ValueError("Tài khoản không có quyền kho yêu cầu.")
            outer_site = self.site if self._scope_depth else None
            if site != self.site:
                previous_site, previous_session = self.site, self.session
                self.session = self._site_sessions[site]
                self.site = site
                try:
                    self._bind()
                except Exception:
                    self.site, self.session = previous_site, previous_session
                    raise
            self._scope_depth += 1
            try:
                yield
            finally:
                self._scope_depth -= 1
                if outer_site is not None and self.site != outer_site:
                    self.site = outer_site
                    self.session = self._site_sessions[outer_site]
                    try:
                        self._bind()
                    except Exception:
                        self._ready = False
                        wms_sessions.detach_desktop(self)
                        raise
                self.checkpoint()

    def refresh_warehouse(self, site):
        """Revalidate the requested warehouse, never the parent's default site."""
        with self.lock:
            child = self._site_transports.get(site)
        if child is None:
            return False
        return child.refresh_session()

    def refresh_session(self):
        """Boolean compatibility only; callers must not interpret False as logout."""
        return self.revalidate_session().healthy

    def revalidate_session(self, *, cooldown=60):
        """Check identity at most once per cooldown, without detaching any warehouse.

        A busy connection or recent attempt is deferred, not expired. This is
        read-only: it never replays the business request that triggered a check.
        """
        if not self.lock.acquire(blocking=False):
            return wms_sessions.SessionHealth("deferred", "connection_busy")
        try:
            if self.closed.is_set():
                return wms_sessions.SessionHealth("unavailable", "connection_closed")
            if self._scope_depth or self._active_scopes:
                return wms_sessions.SessionHealth("deferred", "operation_active")
            if self._parent is None and self._site_transports:
                child = self._site_transports.get(self.site)
                if child is None:
                    return wms_sessions.SessionHealth("unavailable", "warehouse_missing")
                return child.revalidate_session(cooldown=cooldown)
            remaining = max(0, cooldown - (time.monotonic() - self._last_refresh))
            if remaining:
                return wms_sessions.SessionHealth("deferred", "cooldown", remaining)
            self._last_refresh = time.monotonic()
            try:
                wms_sessions.probe_desktop_identity(self.site, self)
            except Exception as error:
                return wms_sessions.session_health_error(error)
            self._ready = True
            return wms_sessions.SessionHealth("healthy")
        finally:
            self.lock.release()

    def install_warehouse_session(
        self, site, config, *, expected_account, cancelled=None, commit_lock=None
    ):
        """Install one verified browser capture only at an idle operation boundary.

        Failed/busy candidates leave all registered transports and their cookie
        jars untouched. No old basket or authentication state is transplanted.
        """
        if self._parent is not None:
            raise ValueError("Chỉ kết nối gốc được thay phiên kho.")
        if not self.lock.acquire(blocking=False):
            return False
        candidate = None
        old_child = None
        old_locked = False
        installed = False
        try:
            if self.closed.is_set():
                raise ValueError("Kết nối WMS đã đóng.")
            if self._active_scopes or self._scope_depth:
                return False
            account, records = self._warehouse_browser_records(site, config)
            if account != expected_account or account != self.account:
                raise ValueError("Phiên phục hồi không cùng tài khoản WMS.")
            old_child = self._site_transports.get(site)
            if old_child is not None:
                old_locked = old_child.lock.acquire(blocking=False)
                if not old_locked or old_child._scope_depth or old_child._active_scopes:
                    return False
            candidate = DirectWms(
                self.owner,
                self.payload_loader,
                self.max_bytes,
                session_factory=self.session_factory,
            )
            candidate.site, candidate.account = site, account
            candidate.user_agent = self._valid_agent(config.get("user_agent", ""))
            for record in records:
                candidate.session.cookies.set_cookie(requests.cookies.create_cookie(**record))
            candidate.probe_session(site)
            if cancelled is not None and cancelled():
                return False
            candidate._parent = self
            candidate.allowed = {site}
            candidate._ready = True
            # A child observes parent close/cancellation without inheriting the
            # parent's mutable cross-warehouse dictionaries or operation locks.
            candidate.closed = self.closed
            candidate.recovery_needed = self.recovery_needed
            old_session = self._site_sessions.get(site)
            with commit_lock if commit_lock is not None else nullcontext():
                if cancelled is not None and cancelled():
                    return False
                wms_sessions.connect_desktop(
                    self.owner,
                    site,
                    candidate.cookies(),
                    "DEM-Direct-API",
                    candidate,
                    verified=True,
                )
                self._site_sessions[site] = candidate.session
                self._site_transports[site] = candidate
                self._verified_sites.add(site)
                self.allowed.add(site)
                if self.site == site:
                    self.session = candidate.session
                self._ready = True
                installed = True
                if old_child is not None:
                    old_child._ready = False
            if old_session is not None:
                old_session.close()
            return True
        finally:
            if candidate is not None and not installed:
                candidate.session.close()
            if old_locked and old_child is not None:
                old_child.lock.release()
            self.lock.release()

    @contextmanager
    def qc_preview_session(self):
        """Independent read-only connection for scanning during a QC batch."""
        with self.lock:
            if not self.ready:
                raise ValueError("Chưa kết nối WMS.")
            preview = DirectWms(
                self.owner,
                self.payload_loader,
                self.max_bytes,
                session_factory=self.session_factory,
            )
            preview.session.cookies = copy.deepcopy(self.session.cookies)
            preview.site, preview.account = self.site, self.account
            preview.user_agent = self.user_agent
            preview.allowed = {self.site}
            preview._ready = True
            preview._qc_read_only = True
        try:
            yield preview
        finally:
            # This connection was never registered as the desktop transport.
            with preview.lock:
                preview.closed.set()
                preview.session.close()

    @contextmanager
    def qc_worker_session(self):
        """Private transport/cookie jar per QC worker; never registered globally."""
        with self.qc_preview_session() as worker:
            worker._qc_read_only = False
            yield worker

    def open(self, request, timeout=20):
        url = urlsplit(request.full_url)
        if (
            request.get_method() != "GET"
            or url.scheme != "https"
            or url.hostname != "wms.ssc.shopee.vn"
            or url.port not in (None, 443)
            or url.username
            or url.password
            or url.fragment
            or url.path not in READ_PATHS
        ):
            raise ValueError("Chỉ cho phép API đọc WMS đã khai báo.")
        with self.lock:
            if self.closed.is_set():
                raise ValueError("Kết nối API đã đóng.")
            return io.BytesIO(self._request("GET", request.full_url, timeout=timeout))

    def ri_putaway(self, operation, device, *, page=1, sku=None, location=None, qty=None):
        if not isinstance(device, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,39}", device):
            raise ValueError("Mã rổ không hợp lệ.")
        base = BASE + "/api/apps/process/returninbound/ristandardputaway/"
        with self.lock:
            if not self.ready:
                raise ValueError("Chưa kết nối WMS.")
            if operation == "list":
                if type(page) is not int or not 1 <= page <= 100:
                    raise ValueError("Trang không hợp lệ.")
                # SKU List contains received quantities and task metadata.
                # Working List contains putaway results and may be empty.
                return self._json(
                    "GET",
                    base
                    + "search_device_id?"
                    + urlencode(dict(device_id=device.upper(), pageno=page, count=2000)),
                )
            if (
                operation != "submit"
                or not isinstance(sku, str)
                or not re.fullmatch(r"[0-9]+_[0-9]+", sku)
                or not isinstance(location, str)
                or not re.fullmatch(re.escape(self.site) + r"(?:-[A-Z0-9_]+){5,}", location)
                or type(qty) is not int
                or not 1 <= qty <= 1000000
            ):
                raise ValueError("Thông tin putaway không hợp lệ hoặc sai kho.")
            # No retry: an interrupted POST can already have changed stock.
            return self._json(
                "POST",
                base + "submit_standard_putaway",
                dict(
                    device_id=device.lower(),
                    sku_id=sku,
                    location_id=location,
                    suggest_location="",
                    suggest_location_info=[],
                    putaway_quantity=qty,
                    is_timeout=0,
                ),
            )

    def arriving_request(self, action, body):
        """Dedicated allowlist; reuse scoped session without touching basket cookies."""
        paths = {"scan": "scan_sheet_id", "accept": "create_accept_reject_arrival"}
        if action not in paths or not isinstance(body, dict) or (self._qc_read_only and action != 'scan'):
            raise ValueError("API Arriving không được hỗ trợ trong kết nối này.")
        with self.lock:
            if not self.ready or self.site not in ("VNDL", "VNDB"):
                raise ValueError("Chưa kết nối đúng kho WMS.")
            if action == "scan" and body.get("wh_code") != self.site:
                raise ValueError("Kho tra Arriving khác kho kết nối.")
            return self._json(
                "POST", BASE + "/api/apps/process/returninbound/arrival/" + paths[action], body
            )

    def ri_qc_request(self, area, action, *, params=None, body=None):
        """Small allowlisted bridge for RI QC, Judging and Receiving.

        The workflow owns validation and durable POST bookkeeping. This bridge
        only selects a known WMS path in the currently scoped warehouse.
        """
        endpoints = {
            "salesorder": {"search_order": "POST", "search_sku_list": "GET"},
            "riasn": {"search_asn_detail": "GET", "get_oms_sku_list": "GET"},
            "riqc": {
                "scan_sheet_id": "GET",
                "scan_sku_id": "GET",
                "search_asn": "GET",
                "get_qc_work_list": "GET",
                "get_qc_sku_info": "GET",
                "save_qc_batch": "POST",
                "complete_qc_task": "POST",
            },
            "judge": {
                "search_sku_checked_list": "GET",
                "scan_sheet_id": "POST",
                "get_working_list": "GET",
                "get_suggest_follow_up": "POST",
                "next_item_judge": "POST",
                "check_is_all_judged": "GET",
                "confirm_judge": "POST",
            },
            "receiving": {
                "get_working_list": "GET",
                "scan_device_id": "POST",
                "get_to_receive_item_list": "GET",
                "select_receiving_asn": "POST",
                "save_received_item": "POST",
            },
        }
        method = endpoints.get(area, {}).get(action)
        if getattr(self, "_qc_read_only", False) and not (area == "salesorder" and action in ("search_order", "search_sku_list")) and (area not in ("riqc", "riasn") or method != "GET"):
            raise ValueError("Phiên tra đơn chỉ được đọc thông tin QC.")
        if (
            method is None
            or not isinstance(params, (dict, type(None)))
            or not isinstance(body, (dict, type(None)))
        ):
            raise ValueError("API RI không được hỗ trợ.")
        if method == "GET" and body is not None or method == "POST" and body is None:
            raise ValueError("Phương thức API RI không hợp lệ.")
        with self.lock:
            if not self.ready or self.site not in ("VNDB", "VNDL"):
                raise ValueError("Chưa kết nối đúng kho WMS.")
            url = BASE + "/api/apps/process/returninbound/" + area + "/" + action
            if area == "salesorder":
                url = BASE + "/api/v2/apps/process/outbound/salesorder/" + action
            if (
                area == "receiving"
                and action in ("scan_device_id", "save_received_item")
                and body is not None
                and body.get("device_id")
            ):
                device = str(body["device_id"]).strip().upper()
                body = {**body, "device_id": device}
                # Replace every WMS-scoped copy so the old basket cannot win
                # when cookies from multiple domain/path scopes coexist.
                for cookie in list(self.session.cookies):
                    if cookie.name == "wms_device_id" and cookie.domain.lstrip(".") in (
                        "",
                        "wms.ssc.shopee.vn",
                        "ssc.shopee.vn",
                    ):
                        self.session.cookies.clear(cookie.domain, cookie.path, cookie.name)
                self.session.cookies.set(
                    "wms_device_id", device, domain="wms.ssc.shopee.vn", path="/", secure=True
                )
            if params:
                url += "?" + urlencode(params)
            return self._json(method, url, body)

    def create_onhand_export(self):
        with self.lock:
            if not self.ready:
                raise ValueError("Chưa kết nối API WMS.")
            return self._json(
                "POST",
                BASE + "/api/v2/apps/basic/reportcenter/create_export_task",
                dict(
                    export_module=3,
                    task_type=86,
                    extra_data=json.dumps(
                        dict(timeRange=1, module=3, taskType=86, include_batch="Y", export_angle=1)
                    ),
                ),
            )

    def onhand_report(self, operation, **params):
        with self.lock:
            if not self.ready:
                raise ValueError("Chưa kết nối API WMS.")
            if operation == "list":
                page, start, end = params["page"], params["start"], params["end"]
                if (
                    type(page) is not int
                    or not 1 <= page <= 100
                    or type(start) is not int
                    or type(end) is not int
                    or not 0 < end - start <= 30 * 86400
                ):
                    raise ValueError("Khoảng đọc Report Center không hợp lệ.")
                return self._json(
                    "GET",
                    BASE
                    + "/api/v2/apps/basic/reportcenter/search_export_task?"
                    + urlencode(
                        dict(pageno=page, count=100, is_myself=1, start_time=start, end_time=end)
                    ),
                )
            if operation == "download":
                from .onhand_report import download_url

                url = download_url(params["url"], self.site)
                return self._request("GET", url, timeout=90, limit=report_protocol.MAX_FILE_BYTES)
            raise ValueError("Thao tác Onhand không hợp lệ.")

    def ri_report(self, operation, **params):
        with self.lock:
            if not self.ready:
                raise ValueError("Chưa kết nối API WMS.")
            report_protocol.validate_request(
                dict(operation=operation, site=self.site, identity="0" * 64, **params)
            )
            body = None
            if operation == "search_asn":
                url = BASE + "/api/apps/process/returninbound/riasn/search_asn"
                body = dict(
                    lm_tracking_number=params["tracking"],
                    sort_field="",
                    sort_type="asc",
                    pageno=params["page"],
                    count=20,
                )
            elif operation == "list":
                url = (
                    BASE
                    + "/api/v2/apps/basic/reportcenter/search_export_task?"
                    + urlencode(
                        dict(
                            pageno=params["page"],
                            count=100,
                            is_myself=1,
                            start_time=params["start"],
                            end_time=params["end"],
                        )
                    )
                )
            elif operation == "create":
                extra = dict(
                    timeRange=(
                        0
                        if params.get("date_reference") == 2
                        else report_protocol.EXPORT_RANGES[params["end"] - params["start"]]
                    ),
                    module=11,
                    taskType=201,
                    date_reference=params.get("date_reference", 1),
                    after_cancel_checking_tag=-1,
                    is_resell_failed=-1,
                    is_resell=-1,
                    time_from=params["start"],
                    time_to=params["end"],
                )
                for key in (
                    "sku_quality_type_list",
                    "task_status_list",
                    "business_type_list",
                    "cb_flag_list",
                    "sku_business_type_list",
                    "inbound_type_list",
                ):
                    extra[key] = [-1]
                url = BASE + "/api/apps/returninboundexport/create_export_task"
                body = dict(export_module=11, task_type=201, extra_data=json.dumps(extra))
            else:
                url = params["url"]
            content = self._request(
                "POST" if body is not None else "GET",
                url,
                body=body,
                timeout=90,
                limit=(
                    report_protocol.MAX_FILE_BYTES
                    if operation == "download"
                    else report_protocol.MAX_JSON_BYTES
                ),
            )
            return {
                "status": 200,
                "body": (
                    base64.b64encode(content).decode("ascii")
                    if operation == "download"
                    else content.decode("utf-8")
                ),
            }

    def close(self):
        if self._parent is not None:
            wms_sessions.detach_desktop(self)
            return
        with self.lock:
            while self._active_scopes:
                self._idle.wait()
            self.closed.set()
            self._ready = False
            wms_sessions.unregister_warehouse_session(self.owner, self)
            wms_sessions.detach_desktop(self)
            for child in self._site_transports.values():
                wms_sessions.detach_desktop(child)
            self._site_transports.clear()
            for session in self._site_sessions.values():
                session.close()
            self._site_sessions.clear()
            self.session.close()
