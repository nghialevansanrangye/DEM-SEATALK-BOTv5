"""Owner-scoped WMS sessions; browser credentials stay inside Google Chrome."""

from contextvars import ContextVar
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request
import uuid
from typing import Any, Callable, Literal

from .config import SITES

request_owner: ContextVar[str | None] = ContextVar("wms_request_owner", default=None)
_LOCK = threading.RLock()
_CONNECT_LOCK = threading.RLock()
_SESSIONS: dict[tuple[str, str], dict[str, Any]] = {}
_WAREHOUSE_SESSIONS: dict[str, Any] = {}
_SESSION_INITIALIZERS: dict[str, Callable] = {}
TTL = 8 * 60 * 60
BASE = "https://wms.ssc.shopee.vn"
PATH = "/api/v2/apps/process/inventory/inventorymap/search_onhand_map"
_SELECTORS = ("wms_setting_whs_v2", "setting_whs_v2", "setting_whs")
_AUTH_COOKIES = ("wms_user_id", "wms_user_skey", "sessionid", "wms_session", "session")


class WmsSessionError(ValueError):
    """Safe session diagnostic, with no URLs or credential values."""

    def __init__(self, message, *, retcode=None):
        super().__init__(message)
        self.retcode = retcode


@dataclass(frozen=True)
class SessionHealth:
    """A failed check is not proof of logout; reasons contain no remote text."""

    status: Literal["healthy", "auth_required", "unavailable", "deferred"]
    reason: str = ""
    retry_after: float = 0

    @property
    def healthy(self) -> bool:
        return self.status == "healthy"


def session_health_error(error):
    """Classify only explicit server authentication rejection as expiry."""
    if authentication_expired(error):
        return SessionHealth("auth_required", "authentication_rejected")
    return SessionHealth("unavailable", "verification_failed")


def probe_desktop_identity(site, transport):
    """Use lightweight identity health when supported by a desktop adapter."""
    if site not in SITES or transport.closed.is_set():
        raise WmsSessionError("Phiên WMS chưa sẵn sàng để kiểm tra.")
    if callable(getattr(type(transport), "probe_identity", None)):
        return transport.probe_identity(site)
    return probe_desktop(site, transport)


def authentication_expired(error):
    """One policy for all callers: a forbidden resource is not a logout."""
    from .errors import RemoteOperationError

    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, RemoteOperationError) and (
            error.http_status == 401 or error.retcode == -224011
        ):
            return True
        if _authentication_expired_direct(error):
            return True
        error = error.__cause__
    return False


def _authentication_expired_direct(error):
    if isinstance(error, WmsSessionError) and error.retcode == -224011:
        return True
    if isinstance(error, HTTPError):
        return error.code == 401
    return isinstance(error, ValueError) and str(error) in {
        "WMS từ chối HTTP 401. Đăng nhập hoặc chọn lại kho trong app.",
        "WMS từ chối HTTP 401. Phiên có thể hết hạn hoặc thiếu quyền; đăng nhập WMS và kết nối lại phiên đúng kho.",
    }


def personal():
    return (
        request_owner.get() is not None and os.environ.get("WMS_AUTH_MODE", "personal") != "server"
    )


def _prune():
    now = time.monotonic()
    for key, entry in list(_SESSIONS.items()):
        transport = entry.get("desktop_opener")
        # An open browser transport follows Chrome's actual login lifetime.
        # Its requests validate the current account/warehouse before and after
        # each read. A local eight-hour timer would disconnect a still-valid
        # browser login; it is only for legacy fixtures.
        expired = entry["expires"] <= now if transport is None else transport.closed.is_set()
        if expired:
            del _SESSIONS[key]


def cookie_context(cookies):
    """Validate a bounded native cookie snapshot without retaining its secrets.

    Selection follows the path/domain precedence already used by the WMS
    adapter. No warehouse selector is created or rewritten by DEM.
    """
    if not isinstance(cookies, list) or not 1 <= len(cookies) <= 200:
        raise ValueError("Chưa đọc được phiên WMS trong cửa sổ đăng nhập.")
    selected: dict[str, tuple[tuple[int, int], str]] = {}
    for item in cookies:
        if not isinstance(item, dict):
            raise ValueError("Cookie WMS không hợp lệ.")
        name, value = item.get("name"), item.get("value")
        domain = str(item.get("domain", "")).lstrip(".").lower()
        path = str(item.get("path", "/"))
        if not domain or not (
            domain == "wms.ssc.shopee.vn" or "wms.ssc.shopee.vn".endswith("." + domain)
        ):
            raise ValueError("Cookie không thuộc WMS.")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9_\-]+", name)
            or not isinstance(value, str)
            or any(c in value for c in "\r\n;")
            or not path.startswith("/")
        ):
            raise ValueError("Cookie WMS không hợp lệ.")
        if not PATH.startswith(path):
            continue
        rank = (len(path), len(domain))
        if name in selected and rank == selected[name][0] and value != selected[name][1]:
            raise ValueError("Phiên WMS có Cookie trùng không xác định được.")
        if name not in selected or rank > selected[name][0]:
            selected[name] = (rank, value)
    values = {key: entry[1] for key, entry in selected.items()}
    if not any(values.values()):
        raise ValueError("Chưa đọc được phiên WMS trong cửa sổ đăng nhập.")
    selectors = {values[key].strip() for key in _SELECTORS if values.get(key, "").strip()}
    if len(selectors) > 1 or selectors and not selectors <= set(SITES):
        raise ValueError("Không xác nhận được kho WMS. Chọn lại kho rồi kết nối.")
    site = next(iter(selectors)) if selectors else "VNDL"
    # Fingerprints detect an account/session change without storing the cookie.
    # If the account ID is present it is sufficient and avoids reconnecting on
    # routine token rotation. Otherwise pin known authentication cookie values.
    identity = (
        [("wms_user_id", values["wms_user_id"])]
        if values.get("wms_user_id")
        else [(key, values[key]) for key in _AUTH_COOKIES if values.get(key)]
    )
    if not identity:
        identity = sorted(
            (key, value)
            for key, value in values.items()
            if key not in _SELECTORS and key != "csrftoken"
        )
    fingerprint = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
    account = values.get("wms_user_id", "")
    if not re.fullmatch(r"[0-9]{1,24}", account):
        account = "Phiên WMS desktop"
    return site, fingerprint, account


def probe_desktop(site, transport):
    """Verify the existing browser against the read-only inventory endpoint.

    This deliberately returns no rows or authentication data. It can also be
    invoked by the in-app check without replacing the registered session.
    """
    if site not in SITES:
        raise ValueError("Kho WMS không hợp lệ.")
    if not getattr(transport, "desktop_transport", False) or transport.closed.is_set():
        raise ValueError("Cửa sổ WMS đã đóng hoặc chưa sẵn sàng.")
    if callable(getattr(type(transport), "probe_session", None)):
        return transport.probe_session(site)
    url = BASE + PATH + f"?count=20&pageno=1&location_id={site}-NRP-01-01-1-10&include_batch=N"
    try:
        with transport.open(
            Request(url, headers={"Accept": "application/json", "X-CCTV-Tenant-Id": "WMS"}),
            timeout=20,
        ) as response:
            body = response.read(2 * 1024 * 1024 + 1)
        if len(body) > 2 * 1024 * 1024:
            raise ValueError("Phản hồi kiểm tra WMS quá lớn.")
        result = json.loads(body)
    except HTTPError as error:
        code = error.code
        error.close()
        raise ValueError(
            "WMS từ chối HTTP " + str(code) + ". Đăng nhập hoặc chọn lại kho trong app."
        ) from None
    except (URLError, TimeoutError, ConnectionError):
        raise ValueError(
            "Cửa sổ WMS không hoàn tất yêu cầu kiểm tra. Kiểm tra mạng và đăng nhập lại."
        ) from None
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("WMS không trả JSON hợp lệ khi kiểm tra phiên.") from None
    if (
        not isinstance(result, dict)
        or result.get("retcode") != 0
        or not isinstance(result.get("data"), dict)
        or not isinstance(result["data"].get("list"), list)
    ):
        retcode = result.get("retcode") if isinstance(result, dict) else None
        detail = " retcode=" + str(retcode) if type(retcode) is int else ""
        raise WmsSessionError(
            "WMS chưa xác nhận phiên đăng nhập cho " + site + "." + detail, retcode=retcode
        )
    for row in result["data"]["list"]:
        if not isinstance(row, dict) or (row.get("whs_id") or row.get("whs_code")) != site:
            raise ValueError("WMS trả dữ liệu kho khác; chọn đúng kho rồi kết nối lại.")
    return {"site": site, "retcode": 0}


def connect_desktop(owner, site, cookies, user_agent, transport, *, verified=False):
    """Replace one owner's selected warehouse only after a read-only API probe."""
    with _CONNECT_LOCK:
        if not isinstance(owner, str) or not owner or site not in SITES:
            raise ValueError("Kho hoặc phiên desktop không hợp lệ.")
        selected, _, account = cookie_context(cookies)
        if selected != site:
            raise ValueError("Kho WMS đã đổi; chọn đúng kho rồi kết nối lại.")
        if not isinstance(user_agent, str) or not re.fullmatch(r"[\x20-\x7e]{1,1024}", user_agent):
            raise ValueError("Thông tin trình duyệt WMS không hợp lệ.")
        if not verified:
            probe_desktop(site, transport)
        with _LOCK:
            _prune()
            if len(_SESSIONS) >= 500:
                raise ValueError("Quá nhiều phiên WMS đang mở.")
            if transport.closed.is_set():
                raise ValueError("Cửa sổ WMS đã đóng trong lúc kết nối.")
            _SESSIONS[(owner, site)] = {
                "desktop_opener": transport,
                "account": account,
                "user_agent": user_agent,
                "identity": uuid.uuid4().hex,
                "expires": time.monotonic() + TTL,
            }
        return {"app": "DEM-Workspace", "site": site, "account": account, "connected": True}


def connect_verified_desktops(owner, transports, user_agent):
    """Atomically replace an owner's verified, site-specific API transports."""
    if not isinstance(owner, str) or not owner or not transports or set(transports) - set(SITES):
        raise ValueError("Phiên WMS không hợp lệ.")
    entries = {}
    accounts = set()
    for site, transport in transports.items():
        if transport.closed.is_set() or cookie_context(transport.cookies())[0] != site:
            raise ValueError("Phiên WMS không khớp kho.")
        account = cookie_context(transport.cookies())[2]
        accounts.add(account)
        entries[(owner, site)] = dict(
            desktop_opener=transport,
            account=account,
            user_agent=user_agent,
            identity=uuid.uuid4().hex,
            expires=time.monotonic() + TTL,
        )
    if len(accounts) != 1:
        raise ValueError("Hai kho WMS không cùng tài khoản.")
    with _CONNECT_LOCK, _LOCK:
        for key in [key for key in _SESSIONS if key[0] == owner]:
            del _SESSIONS[key]
        _SESSIONS.update(entries)


def _entry(site):
    with _LOCK:
        _prune()
        entry = _SESSIONS.get((request_owner.get() or "", site))
        if not entry:
            raise ValueError(
                "Chưa kết nối WMS cho "
                + site
                + ". Đăng nhập WMS và kết nối kho đang chọn trong app."
            )
        return entry


def credentials(site):
    if personal():
        entry = _entry(site)
        # Existing adapters use this opaque marker only as a readiness guard.
        # Native requests never copy an authentication cookie into urllib.
        if entry.get("desktop_opener") is not None:
            return "__desktop_session__", "", ""
        return entry["cookie"], "", entry.get("csrf", "")  # Explicit offline fixtures.
    return tuple(
        os.environ.get("WMS_" + site + "_" + key, "")
        for key in ("COOKIE", "BEARER_TOKEN", "CSRF_TOKEN")
    )


def desktop_opener(site):
    if not personal():
        return None
    return _entry(site).get("desktop_opener")


def desktop_matches(owner, site, transport):
    """Check the exact verified native transport without touching the GUI."""
    with _LOCK:
        _prune()
        entry = _SESSIONS.get((owner, site))
        return (
            entry is not None
            and entry.get("desktop_opener") is transport
            and transport is not None
            and not transport.closed.is_set()
        )


def detach_desktop(transport):
    with _LOCK:
        for key, entry in list(_SESSIONS.items()):
            if entry.get("desktop_opener") is transport:
                del _SESSIONS[key]


def disconnect(owner, payload=None):
    with _LOCK:
        for key in [key for key in _SESSIONS if key[0] == owner]:
            del _SESSIONS[key]
    return {"disconnected": True}


def browser_headers(site):
    if not personal():
        return {}
    entry = _entry(site)
    return {"Origin": BASE, "Referer": BASE + "/home", "User-Agent": entry.get("user_agent", "")}


def status(owner):
    with _LOCK:
        _prune()
        shared = _WAREHOUSE_SESSIONS.get(owner)
        entries = {site: _SESSIONS.get((owner, site), {}) for site in SITES}
    # A coordinator owns its scope lock when registering a native transport.
    # Do not acquire coordinator locks while holding the registry lock.
    can_switch = shared is not None and shared.ready
    verified = getattr(shared, "_site_transports", None)
    return {
        site: {
            "connected": bool(entries[site]),
            "account": entries[site].get(
                "account", shared.account if shared is not None and can_switch else ""
            ),
            "can_switch": can_switch and (not isinstance(verified, dict) or site in verified),
        }
        for site in SITES
    }


def register_session_initializer(owner, initializer):
    with _LOCK:
        _SESSION_INITIALIZERS[owner] = initializer


def unregister_session_initializer(owner, initializer):
    with _LOCK:
        if _SESSION_INITIALIZERS.get(owner) == initializer:
            _SESSION_INITIALIZERS.pop(owner, None)


def register_warehouse_session(owner, coordinator):
    if not isinstance(owner, str) or not owner or not coordinator.ready:
        raise ValueError("Chưa xác nhận phiên đăng nhập WMS.")
    with _LOCK:
        _WAREHOUSE_SESSIONS[owner] = coordinator


def parallel_warehouses(owner):
    with _LOCK:
        coordinator = _WAREHOUSE_SESSIONS.get(owner)
    return bool(
        coordinator is not None
        and getattr(coordinator, "parallel_sites", False) is True
        and coordinator.ready
    )


def unregister_warehouse_session(owner, coordinator=None):
    with _LOCK:
        if coordinator is None or _WAREHOUSE_SESSIONS.get(owner) is coordinator:
            _WAREHOUSE_SESSIONS.pop(owner, None)


def try_refresh(site):
    """Ask only the current owner's coordinator to renew its existing session."""
    if site not in SITES:
        return False
    with _LOCK:
        coordinator = _WAREHOUSE_SESSIONS.get(request_owner.get() or "")
    refresh_warehouse = getattr(type(coordinator), "refresh_warehouse", None)
    if coordinator is not None and callable(refresh_warehouse):
        if coordinator.refresh_warehouse(site) is True:
            return True
        return initialize_session() and status(request_owner.get() or "")[site]["connected"]
    refresh = getattr(coordinator, "refresh_session", None)
    if not callable(refresh):
        return False
    # Refresh owns the window scope lock and may re-register a transport.
    # Never hold the registry lock while invoking it.
    return refresh() is True


def initialize_session():
    """Wait for this owner's recovery before a new operation, never replay a write."""
    with _LOCK:
        initializer = _SESSION_INITIALIZERS.get(request_owner.get() or "")
    if initializer is None:
        return False
    initializer()
    return True


@contextmanager
def warehouse_scope(site):
    """Serialize a complete warehouse operation through one logged-in window."""
    if site not in SITES:
        raise ValueError("Kho WMS không hợp lệ.")
    with _LOCK:
        coordinator = _WAREHOUSE_SESSIONS.get(request_owner.get() or "")
        initializer = _SESSION_INITIALIZERS.get(request_owner.get() or "")
    children = getattr(coordinator, "_site_transports", None)
    child = children.get(site) if isinstance(children, dict) else None
    needs_recovery = (
        coordinator is None
        or not getattr(coordinator, "ready", True)
        or (child is not None and not child.ready)
    )
    if needs_recovery and initializer is not None:
        # Login may perform network I/O; never hold the registry lock here.
        initializer()
        with _LOCK:
            coordinator = _WAREHOUSE_SESSIONS.get(request_owner.get() or "")
        if coordinator is None:
            raise ValueError("Chưa tự lấy được phiên WMS. Vui lòng thử lại lệnh.")
    if coordinator is None:
        yield
    else:
        with coordinator.scope(site):
            yield


def cache_identity(site):
    if personal():
        entry = _entry(site)
        identity = entry.get("identity", "|".join(credentials(site)))
    else:
        identity = "|".join(credentials(site))
    return hashlib.sha256(
        ((request_owner.get() or "") + "|" + site + "|" + identity).encode()
    ).hexdigest()
