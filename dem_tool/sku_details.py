"""WMS per-SKU product details and supplier lookup; image URLs are strictly CDN scoped."""

from .config import SITES

from . import wms_sessions
import json
import os
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError

BASE = "https://wms.ssc.shopee.vn"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def configured(site):
    if wms_sessions.personal():
        return wms_sessions.available(site, wms_sessions.request_owner.get())
    return bool(
        os.environ.get("WMS_" + site + "_COOKIE") or os.environ.get("WMS_" + site + "_BEARER_TOKEN")
    )


def image_url(value):
    if not isinstance(value, str):
        return None
    try:
        p = urlsplit(value)
        if (
            p.scheme == "https"
            and p.hostname == "mms.img.susercontent.com"
            and p.port in (None, 443)
            and not p.username
            and not p.password
            and not p.query
            and not p.fragment
            and p.path not in ("", "/")
        ):
            return value
    except ValueError:
        pass
    return None


def fetch(site, sku, max_bytes, opener=None):
    if site not in SITES or not isinstance(sku, str) or not sku.strip() or len(sku) > 160:
        raise ValueError("Kho hoặc SKU không hợp lệ.")
    cookie, token, csrf = wms_sessions.credentials(site)
    if not cookie and not token:
        raise ValueError("Thiếu phiên WMS riêng cho " + site + ".")
    # sku_detail has no whs_id: verify explicit warehouse selectors in the configured cookie when present.
    for key in ("wms_setting_whs_v2", "setting_whs_v2", "setting_whs"):
        values = re.findall(r"(?:^|;\s*)" + key + r"=([^;]*)", cookie)
        if values and values[-1].strip() and values[-1].strip() != site:
            raise ValueError("Cookie WMS đang chọn kho khác " + site + ".")
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "X-CCTV-Tenant-Id": "WMS",
    }
    headers.update(wms_sessions.browser_headers(site))
    if cookie:
        headers["Cookie"] = cookie
    if token:
        headers["Authorization"] = "Bearer " + token
    if csrf:
        headers["X-CSRFToken"] = csrf
    if any("\r" in x or "\n" in x for x in headers.values()):
        raise ValueError("Thông tin xác thực phải trên một dòng.")
    opener = opener or wms_sessions.desktop_opener(site) or build_opener(NoRedirect())

    def get(path, params):
        try:
            with opener.open(
                Request(BASE + path + "?" + urlencode(params), headers=headers), timeout=20
            ) as response:
                raw = response.read(max_bytes + 1)
        except HTTPError as e:
            raise ValueError(
                "WMS chi tiết SKU trả HTTP " + str(e.code) + ". Kiểm tra phiên/quyền truy cập."
            ) from None
        except (URLError, TimeoutError):
            raise ValueError("Không kết nối được WMS chi tiết SKU.") from None
        if len(raw) > max_bytes:
            raise ValueError("Response SKU quá lớn.")
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ValueError("WMS không trả JSON hợp lệ.") from None
        if (
            not isinstance(payload, dict)
            or payload.get("retcode") != 0
            or not isinstance(payload.get("data"), dict)
        ):
            raise ValueError("WMS không trả chi tiết SKU thành công.")
        return payload["data"]

    d = get("/api/v2/apps/basic/sku/sku_detail", {"sku_id": sku})
    if d.get("sku_id") != sku:
        raise ValueError("Chi tiết trả về sai SKU.")
    images = []
    if not isinstance(d.get("image_list", []), list):
        raise ValueError("Danh sách ảnh SKU sai định dạng.")
    for value in d.get("image_list", []):
        safe = image_url(value)
        if safe and safe not in images:
            images.append(safe)
    category = ""
    for n in range(5, 0, -1):
        text = d.get("category_l" + str(n))
        if isinstance(text, str) and ";" in text and text.split(";", 1)[1].strip():
            category = text.split(";", 1)[1].strip()
            break
    abc_label = ""
    raw_abc = d.get("abc_level")
    if isinstance(raw_abc, str) and re.fullmatch(r"[A-Za-z]", raw_abc.strip()):
        abc_label = raw_abc.strip().upper()
    # Numeric enum meanings must come from a verified WMS enum configuration, never a guessed order.
    try:
        mapping = json.loads(os.environ.get("WMS_ABC_MAP", "{}"))
        candidate = mapping.get(str(raw_abc), "") if isinstance(mapping, dict) else ""
        if isinstance(candidate, str) and re.fullmatch(r"[A-Za-z]", candidate.strip()):
            abc_label = candidate.strip().upper()
    except ValueError:
        pass
    result = dict(
        site=site,
        sku=sku,
        name=str(d.get("sku_name") or ""),
        images=images[:30],
        supplier_id=str(d.get("supplier_id") or ""),
        supplier_name="",
        category=category,
        shop_id=str(d.get("shopid")) if d.get("shopid") not in (None, 0, "0", "") else "",
        abc_code=raw_abc,
        abc_label=abc_label,
        warnings=[],
    )
    # Use supplier ID from sku_detail, rather than guessing among different suppliers.
    try:
        suppliers = []
        total = None
        for page in range(1, 102):
            sd = get(
                "/api/v2/apps/basic/supplier/search_supplier_sku",
                {"sku_id": sku, "with_all_status": 1, "count": 1000, "pageno": page},
            )
            batch = sd.get("list")
            current = sd.get("total")
            if (
                not isinstance(batch, list)
                or type(current) is not int
                or current < 0
                or current > 100000
                or sd.get("pageno") != page
            ):
                raise ValueError("Phân trang nhà cung cấp không hợp lệ.")
            if total is None:
                total = current
            if current != total:
                raise ValueError("Danh sách nhà cung cấp thay đổi trong lúc tải.")
            if any(not isinstance(r, dict) or r.get("sku_id") != sku for r in batch):
                raise ValueError("Nhà cung cấp trả sai SKU.")
            suppliers.extend(batch)
            if len(suppliers) > total:
                raise ValueError("Thừa bản ghi nhà cung cấp.")
            if len(suppliers) == total:
                break
            if not batch:
                raise ValueError("Thiếu trang nhà cung cấp.")
        else:
            raise ValueError("Quá nhiều trang nhà cung cấp.")
        candidates = [
            r
            for r in suppliers
            if not r.get("is_deleted")
            and (not result["supplier_id"] or str(r.get("supplier_id")) == result["supplier_id"])
        ]
        ids = {str(r["supplier_id"]) for r in candidates if r.get("supplier_id")}
        if not result["supplier_id"] and len(ids) == 1:
            result["supplier_id"] = ids.pop()
        names = {str(r["supplier_name"]) for r in candidates if r.get("supplier_name")}
        if len(names) == 1:
            result["supplier_name"] = names.pop()
        elif len(names) > 1:
            result["warnings"].append("Nhà cung cấp có nhiều tên; chưa tự chọn.")
    except ValueError as e:
        result["warnings"].append(str(e))
    return result
