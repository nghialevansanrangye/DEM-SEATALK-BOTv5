"""Read-only WMS adapter with native desktop transport and strict pagination checks."""

from . import wms_sessions
import json
import gzip
import zlib
import io
import os
import re
import socket
import hashlib
import threading
import time
from collections import OrderedDict
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError

PATH = "/api/v2/apps/process/inventory/inventorymap/search_onhand_map"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SnapshotChanged(ValueError):
    """Inventory pagination changed during a read; the snapshot must be restarted."""


def _fetch_uncached(
    site, url, max_rows, max_bytes, opener=None, include_locations=False, *, sessions=None
):
    sessions = sessions or wms_sessions
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.hostname != "wms.ssc.shopee.vn"
        or parts.path != PATH
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
    ):
        raise ValueError("WMS URL phải là HTTPS search_onhand_map trên wms.ssc.shopee.vn.")
    cookie, token, csrf = sessions.credentials(site)
    for name in ("wms_setting_whs_v2", "setting_whs_v2", "setting_whs"):
        selectors = re.findall(r"(?:^|;\s*)" + name + r"=([^;]*)", cookie)
        if selectors and selectors[-1].strip() and selectors[-1].strip() != site:
            raise ValueError(
                "Cookie WMS đang chọn kho "
                + selectors[-1].strip()
                + ", không phải "
                + site
                + ". Chọn đúng kho trong cửa sổ WMS rồi kết nối lại."
            )
    if not cookie and not token:
        raise ValueError(
            "Thiếu thông tin xác thực WMS riêng cho " + site + ". Xem HUONG_DAN_WMS.md."
        )
    headers = {"Accept": "application/json", "Accept-Encoding": "gzip", "X-CCTV-Tenant-Id": "WMS"}
    headers.update(sessions.browser_headers(site))
    if cookie:
        headers["Cookie"] = cookie
    if token:
        headers["Authorization"] = "Bearer " + token
    if csrf:
        headers["X-CSRFToken"] = csrf
    if any("\r" in v or "\n" in v for v in headers.values()):
        raise ValueError("Thông tin xác thực phải nằm trên một dòng.")
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    size = int(query.get("count", "20"))
    if opener is None:
        size = int(os.environ.get("WMS_PAGE_SIZE", str(size)))
    if not 1 <= size <= 100:
        raise ValueError("WMS count phải từ 1 đến 100.")
    opener = opener or build_opener(NoRedirect())
    records, total, seen = [], None, set()
    for page in range(1, max_rows + 2):
        query.update(count=str(size), pageno=str(page))
        target = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
        for attempt in range(2):
            try:
                with _NETWORK_SLOTS:
                    with opener.open(Request(target, headers=headers), timeout=20) as response:
                        raw = response.read(max_bytes + 1)
                        encoding = (
                            getattr(response, "headers", {}).get("Content-Encoding", "").lower()
                        )
                break
            except HTTPError as exc:
                if exc.code in (502, 503, 504) and attempt == 0:
                    time.sleep(0.2)
                    continue
                if exc.code in (401, 403):
                    raise ValueError(
                        "WMS từ chối HTTP "
                        + str(exc.code)
                        + ". Phiên có thể hết hạn hoặc thiếu quyền; đăng nhập WMS và kết nối lại phiên đúng kho."
                    ) from None
                if exc.code == 429:
                    raise ValueError(
                        "WMS giới hạn tần suất (429). Chờ rồi tra ít zone hơn; ứng dụng không tự gọi lại liên tục."
                    ) from None
                raise ValueError(
                    "WMS trả HTTP "
                    + str(exc.code)
                    + " tại trang "
                    + str(page)
                    + ". Kết quả cũ được giữ."
                ) from None
            except (URLError, TimeoutError, ConnectionError, socket.timeout):
                if attempt == 0:
                    time.sleep(0.2)
                    continue
                raise ValueError(
                    "Mất kết nối WMS ở trang "
                    + str(page)
                    + " sau một lần thử lại. Kiểm tra mạng/VPN rồi bấm cập nhật lại."
                ) from None
        if len(raw) > max_bytes:
            raise ValueError("Trang WMS vượt giới hạn dung lượng.")
        if encoding == "gzip":
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
                    raw = compressed.read(max_bytes + 1)
            except (OSError, EOFError, zlib.error):
                raise ValueError("WMS trả dữ liệu nén không hợp lệ.") from None
            if len(raw) > max_bytes:
                raise ValueError("Trang WMS giải nén vượt giới hạn dung lượng.")
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ValueError("WMS không trả JSON; kiểm tra phiên đăng nhập.") from None
        if not isinstance(payload, dict) or payload.get("retcode") != 0:
            code = payload.get("retcode") if isinstance(payload, dict) else "không rõ"
            raise ValueError(
                "WMS báo lỗi retcode="
                + str(code)
                + ". Kiểm tra phiên đăng nhập và quyền; dữ liệu hiện tại được giữ."
            )
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("list"), list):
            raise ValueError("Cấu trúc WMS không đúng data.list.")
        current_total = data.get("total")
        if type(current_total) is not int or current_total < 0 or current_total > max_rows:
            raise ValueError("Tổng bản ghi WMS không hợp lệ hoặc vượt DEM_MAX_ROWS.")
        if total is None:
            total = current_total
        if total != current_total:
            raise SnapshotChanged("Tồn kho thay đổi trong lúc tải. Hãy đồng bộ lại.")
        if data.get("pageno") != page:
            raise ValueError("WMS trả sai trang; dừng để tránh thiếu dữ liệu.")
        reported = data.get("count")
        if type(reported) is int and 1 <= reported <= 100:
            if page > 1 and reported != size and len(records) + len(data["list"]) < current_total:
                raise ValueError("WMS thay đổi kích thước trang; hãy tra cứu lại để tránh bỏ sót.")
            size = reported
        batch = data["list"]
        for row in batch:
            if not isinstance(row, dict) or row.get("whs_id") != site:
                raise ValueError("WMS trả dữ liệu sai kho. Kiểm tra phiên đăng nhập " + site + ".")
            if not row.get("sku_id") or not row.get("location_id"):
                raise ValueError("WMS thiếu SKU hoặc vị trí.")
            if query.get("zone_id") and row.get("zone_id") != query["zone_id"]:
                raise ValueError("WMS trả dữ liệu ngoài khu vực đã chọn.")
            key = (row["sku_id"], row["location_id"], row.get("batch_no"))
            if key in seen:
                raise SnapshotChanged("WMS trả bản ghi trùng giữa các trang. Hãy đồng bộ lại.")
            seen.add(key)
            records.append(row)
        if len(records) > total:
            raise SnapshotChanged("Số bản ghi WMS vượt tổng khai báo.")
        if len(records) == total:
            break
        if not batch:
            raise SnapshotChanged("WMS thiếu trang dữ liệu. Hãy đồng bộ lại.")
    # Aggregate by SKU across locations; keep all location codes and barcodes.
    groups = {}
    for r in records:
        sku = str(r["sku_id"])
        if sku not in groups:
            groups[sku] = {"first": r, "qty": 0, "locations": [], "barcodes": []}
        g = groups[sku]
        qty = r.get("on_hand_quantity")
        if not isinstance(qty, (int, float)) or isinstance(qty, bool):
            raise ValueError("Số lượng WMS không hợp lệ.")
        g["qty"] += qty
        if r["location_id"] not in g["locations"]:
            g["locations"].append(r["location_id"])
        codes = r.get("upc_code_list") or []
        if not isinstance(codes, list):
            raise ValueError("Danh sách UPC không hợp lệ.")
        for code in codes:
            if str(code) not in g["barcodes"]:
                g["barcodes"].append(str(code))
    rows = []
    for sku, g in groups.items():
        r = g["first"]
        row = [""] * 31
        row[0], row[1], row[5], row[12], row[30] = (
            sku,
            str(r.get("sku_name") or ""),
            str(g["qty"]),
            ", ".join(g["locations"]),
            ",".join(g["barcodes"]),
        )
        rows.append(row)
    result = {
        "rows": rows,
        "count": len(rows),
        "record_count": len(records),
        "pages": page,
        "source": "WMS",
        "zone": query.get("zone_id", ""),
    }
    if include_locations:
        locations = {}
        for r in records:
            key = (str(r["sku_id"]), str(r["location_id"]))
            if key not in locations:
                locations[key] = {
                    "sku": key[0],
                    "name": str(r.get("sku_name") or ""),
                    "location": key[1],
                    "zone": str(r.get("zone_id") or ""),
                    "quantity": 0,
                    "barcodes": [],
                }
            item = locations[key]
            item["quantity"] += r["on_hand_quantity"]
            for code in r.get("upc_code_list") or []:
                if str(code) not in item["barcodes"]:
                    item["barcodes"].append(str(code))
        result["locations"] = list(locations.values())
    return result


# Shared short-lived cache for input and search. Credential fingerprints prevent cross-session reuse.
_NETWORK_SLOTS = threading.BoundedSemaphore(3)
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()
_FLIGHTS = {}
_CACHE_MAX_RECORDS = 100000


class _Flight:
    def __init__(self):
        self.event = threading.Event()
        self.result = None
        self.error = None


def _cache_key(site, url, sessions=None):
    sessions = sessions or wms_sessions
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.pop("pageno", None)
    query.pop("count", None)
    identity = sessions.cache_identity(site)
    return (
        site,
        urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(sorted(query.items())), "")),
        hashlib.sha256(identity.encode()).digest(),
    )


def fetch(
    site,
    url,
    max_rows,
    max_bytes,
    opener=None,
    include_locations=False,
    force=False,
    *,
    sessions=None,
):
    """Read through the caller's session provider with shared validation/cache rules.

    Adapters supply their request-scoped provider; core callers use the bot
    provider by default. No module globals are replaced to switch identities.
    """
    sessions = sessions or wms_sessions
    # Native API transports retain their own account and warehouse validation.
    # Their reads deliberately bypass the legacy environment credential cache.
    if opener is None:
        opener = sessions.desktop_opener(site)
    if opener is not None:
        return _fetch_uncached(
            site, url, max_rows, max_bytes, opener, include_locations, sessions=sessions
        )
    key = _cache_key(site, url, sessions)
    owner = False
    cached = False
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry and time.monotonic() - entry[0] < 120 and not force:
            _CACHE.move_to_end(key)
            result = entry[1]
            cached = True
            flight = None
        else:
            flight = _FLIGHTS.get(key)
            if flight is None:
                flight = _Flight()
                _FLIGHTS[key] = flight
                owner = True
    if not cached:
        if owner:
            try:
                result = _fetch_uncached(
                    site, url, max_rows, max_bytes, include_locations=True, sessions=sessions
                )
                with _CACHE_LOCK:
                    _CACHE[key] = (time.monotonic(), result)
                    _CACHE.move_to_end(key)
                    while (
                        len(_CACHE) > 40
                        or sum(item[1]["record_count"] for item in _CACHE.values())
                        > _CACHE_MAX_RECORDS
                    ):
                        _CACHE.popitem(last=False)
                    flight.result = result
            except Exception as exc:
                flight.error = exc
            finally:
                with _CACHE_LOCK:
                    _FLIGHTS.pop(key, None)
                    flight.event.set()
        else:
            if not flight.event.wait(300):
                raise ValueError("Lượt tải cùng zone đang quá lâu. Hãy chọn ít zone và thử lại.")
        if flight.error is not None:
            raise flight.error
        result = flight.result
    if result["record_count"] > max_rows:
        raise ValueError("Kết quả vượt giới hạn tổng dòng; chọn ít zone hơn.")
    output = dict(result)
    output["cached"] = cached
    if not include_locations:
        output.pop("locations", None)
    return output
