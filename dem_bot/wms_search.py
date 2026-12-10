"""Read-only WMS search, independent of input synchronization and inventory drafts."""

from .config import SITES

import os
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import wms
from . import wms_sessions

MAX_SCOPES = 40
MONTH_RULE = "Đoạn số ngay trước đoạn cuối của loc (1–12)."


def month_from_location(location):
    parts = str(location).strip().upper().split("-")
    if len(parts) < 6 or not parts[-2].isdigit():
        return None
    month = int(parts[-2])
    return month if 1 <= month <= 12 else None


def normalize_scopes(site, scopes):
    """Return unique (scope, zone) pairs, rejecting locations from another warehouse."""
    if site not in SITES:
        raise ValueError("Chọn kho VNDL hoặc VNDB.")
    if not isinstance(scopes, list) or not 1 <= len(scopes) <= MAX_SCOPES:
        raise ValueError("Chọn từ 1 đến 40 khu/vị trí.")
    selected = []
    for raw in scopes:
        if not isinstance(raw, str):
            raise ValueError("Khu/vị trí phải là mã văn bản.")
        scope = raw.strip().upper()
        if len(scope) > 100 or not re.fullmatch(r"[A-Z0-9_]+(?:-[A-Z0-9_]+)*", scope):
            raise ValueError("Mã khu/vị trí không hợp lệ.")
        parts = scope.split("-")
        if len(parts) > 1 and parts[0] != site:
            raise ValueError("Vị trí " + scope + " không thuộc kho " + site + ".")
        zone = parts[1] if len(parts) > 1 else scope
        if (scope, zone) not in selected:
            selected.append((scope, zone))
    return selected


def configured_endpoint(site, sessions=None):
    sessions = sessions or wms_sessions
    default = (
        "https://wms.ssc.shopee.vn" + wms.PATH + "?count=100&pageno=1&include_batch=N"
        if sessions.personal()
        else ""
    )
    parts = urlsplit(os.environ.get("COMPANY_API_" + site + "_URL", "") or default)
    if parts.scheme != "https" or parts.hostname != "wms.ssc.shopee.vn" or parts.path != wms.PATH:
        raise ValueError("Chưa cấu hình API WMS search_onhand_map cho " + site + ".")
    return parts, dict(parse_qsl(parts.query, keep_blank_values=True))


def query_url(parts, query):
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def matches_scope(item, selected):
    if not selected:
        return True
    location = item["location"].upper()
    return any(
        item["zone"] == zone
        and (scope == zone or location == scope or location.startswith(scope + "-"))
        for scope, zone in selected
    )


def location_rows(payload, selected):
    return [
        {**item, "month": month_from_location(item["location"])}
        for item in payload["locations"]
        if matches_scope(item, selected)
    ]


def search(
    site,
    scopes,
    max_rows,
    max_bytes,
    opener=None,
    force=False,
    sku_upc_code="",
    page_size=None,
    *,
    sessions=None,
    fetcher=None,
):
    """Fetch a SKU across zones, or fetch explicitly selected zones with pagination.

    Authentication, warehouse validation, caching and completeness checks stay in
    wms.fetch. A failed request never returns a partial success to the frontend.
    """
    fetcher = fetcher or wms.fetch
    if site not in SITES:
        raise ValueError("Kho không hợp lệ.")
    if not isinstance(sku_upc_code, str) or (
        sku_upc_code and not re.fullmatch(r"[0-9]+(?:_[0-9]+)?", sku_upc_code)
    ):
        raise ValueError("Mã SKU/UPC không hợp lệ.")
    selected = normalize_scopes(site, scopes) if scopes or not sku_upc_code else []
    parts, query = configured_endpoint(site, sessions)
    if page_size is not None:
        if type(page_size) is not int or not 1 <= page_size <= 100:
            raise ValueError("Kích thước trang WMS không hợp lệ.")
        query["count"] = str(page_size)

    if sku_upc_code:
        # A URL saved from input sync must not retain an old scope filter.
        query.pop("zone_id", None)
        query.pop("location_id", None)
        query.update(sku_upc_code=sku_upc_code, pageno="1")
        payload = fetcher(
            site,
            query_url(parts, query),
            max_rows,
            max_bytes,
            opener,
            include_locations=True,
            force=force,
        )
        rows = location_rows(payload, selected)
        return {
            "site": site,
            "rows": rows,
            "count": len(rows),
            "scanned_records": payload["record_count"],
            "pages": payload["pages"],
            "cached_zones": ["SKU"] if payload.get("cached") else [],
        }

    # Zone reads must enumerate the whole selected scope. A saved endpoint may
    # originate from a previous SKU/location lookup; those filters would hide
    # inventory that is missing from the comparison file.
    query.pop("sku_upc_code", None)
    query.pop("location_id", None)
    zones = list(dict.fromkeys(zone for _, zone in selected))
    rows = []
    pages = 0
    scanned = 0
    cached_zones = []
    for zone in zones:
        zone_query = {**query, "zone_id": zone, "pageno": "1"}
        payload = fetcher(
            site,
            query_url(parts, zone_query),
            max_rows - scanned,
            max_bytes,
            opener,
            include_locations=True,
            force=force,
        )
        if payload.get("cached"):
            cached_zones.append(zone)
        scanned += payload["record_count"]
        pages += payload["pages"]
        if scanned > max_rows:
            raise ValueError("Kết quả vượt giới hạn dòng; chọn ít khu hơn.")
        rows.extend(location_rows(payload, selected))

    return {
        "site": site,
        "scopes": [scope for scope, _ in selected],
        "zones": zones,
        "rows": rows,
        "count": len(rows),
        "scanned_records": scanned,
        "pages": pages,
        "cached_zones": cached_zones,
        "month_rule": MONTH_RULE,
    }
