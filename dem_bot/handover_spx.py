"""SPX order-status evidence for bot messages only; never changes mail data."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import re
import time

import requests

from .spx_session import (
    SpxError,
    SpxLoginRequired,
    SpxRequestRejected,
    cookie_value,
    load_config,
    strip_ephemeral_headers,
)

URL = "https://spx.shopee.vn/api/fleet_order/order/detail/tracking_info"
SEARCH_URL = "https://spx.shopee.vn/api/fleet_order/order/tracking_list/search"
SEARCH_BATCH_SIZE = 50
MAX_WORKERS = 4
RETRYABLE_HTTP_STATUSES = frozenset({429, 502, 503, 504})
TRACKING = re.compile(r"SPXVN[0-9]+[A-Z]*\Z")


class _TransientSpxError(SpxError):
    pass


def _flow_and_status(row):
    if not isinstance(row, dict):
        raise SpxError("SPX trả trạng thái đơn không hợp lệ.")
    info = row.get("order_info")
    if info is not None:
        if (
            not isinstance(info, dict)
            or type(info.get("order_flow")) is not int
            or type(row.get("display_status")) is not int
            or info["order_flow"] < 0
            or row["display_status"] < 0
        ):
            raise SpxError("SPX trả trạng thái đơn không hợp lệ.")
        return info["order_flow"], row["display_status"]
    if (
        type(row.get("order_flow")) is not int
        or type(row.get("order_status")) is not int
        or row["order_flow"] < 0
        or row["order_status"] < 0
    ):
        raise SpxError("SPX trả trạng thái đơn không hợp lệ.")
    return row["order_flow"], row["order_status"]


def _status(row):
    flow, current = _flow_and_status(row)
    # Use current detail/order status, never a historical tracking_list event.
    return "returned" if flow == 2 and current == 6 else "other"


def query(root, codes, *, session=None):
    codes = list(codes)
    try:
        return _query(root, codes, session=session)
    except (SpxLoginRequired, SpxRequestRejected):
        if session is not None:
            raise
        from .spx_login import login

        login(root, codes[0])
        statuses = _query(root, codes)
        # Newly authenticated sessions may briefly return an empty search result.
        # Keep resolved evidence and retry only unresolved codes, without another login.
        for delay in (1, 2):
            unresolved = [code for code in codes if _state(statuses.get(code)) == "unknown"]
            if not unresolved:
                break
            time.sleep(delay)
            statuses.update(_query(root, unresolved))
        return statuses


def _build_headers(config):
    cookie = config["cookie"]
    return {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json;charset=UTF-8",
        "app": "FMS Portal",
        "origin": "https://spx.shopee.vn",
        "referer": "https://spx.shopee.vn/",
        "x-csrftoken": cookie_value(cookie, "csrftoken"),
        "device-id": cookie_value(cookie, "spx-admin-device-id"),
        **strip_ephemeral_headers(config["headers"]),
        "cookie": cookie,
    }


def _read_json(response, deadline):
    if response.status_code == 401 or response.is_redirect:
        raise SpxLoginRequired("SPX yêu cầu xác thực lại phiên đăng nhập.")
    if response.status_code == 403:
        raise SpxRequestRejected(
            "SPX từ chối request tra cứu (HTTP 403); chưa thể kết luận thiếu/dư."
        )
    if response.status_code in RETRYABLE_HTTP_STATUSES:
        raise _TransientSpxError("SPX đang bận hoặc giới hạn tốc độ.")
    if response.status_code != 200:
        raise SpxError("SPX từ chối tra cứu trạng thái đơn.")
    body = bytearray()
    for part in response.iter_content(65536):
        if time.monotonic() >= deadline:
            raise SpxError("Đã hết thời gian kiểm tra SPX; chưa xác minh đủ các mã.")
        if len(body) + len(part) > 2 * 1024 * 1024:
            raise SpxError("Phản hồi SPX quá lớn.")
        body.extend(part)
    try:
        return json.loads(body)
    except (UnicodeError, json.JSONDecodeError):
        raise SpxError("SPX trả dữ liệu không hợp lệ.") from None


def _post_search(session, headers, body, deadline):
    for attempt in range(3):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SpxError("Đã hết thời gian kiểm tra SPX; chưa xác minh đủ các mã.")
        try:
            with session.post(
                SEARCH_URL,
                json=body,
                headers=headers,
                timeout=min(30, remaining),
                allow_redirects=False,
                stream=True,
            ) as response:
                payload = _read_json(response, deadline)
        except (requests.RequestException, _TransientSpxError) as error:
            if attempt < 2:
                delay = min(0.4 * (attempt + 1), max(0.0, deadline - time.monotonic()))
                if delay > 0:
                    time.sleep(delay)
                    continue
            if isinstance(error, _TransientSpxError):
                raise SpxError(str(error)) from None
            raise SpxError("Không kết nối được API SPX.") from None
        if isinstance(payload, dict) and payload.get("error") == 48500102:
            raise SpxLoginRequired("SPX yêu cầu đăng nhập lại.")
        if (
            not isinstance(payload, dict)
            or type(payload.get("retcode")) is not int
            or payload["retcode"] != 0
        ):
            raise SpxError("SPX từ chối phiên hoặc truy vấn trạng thái đơn.")
        return payload


def _search_batch(session, headers, batch, deadline):
    batch_set = set(batch)
    found = {}
    page_no = 1
    while page_no <= len(batch):
        payload = _post_search(
            session,
            headers,
            {"count": SEARCH_BATCH_SIZE, "page_no": page_no, "search_id_list": batch},
            deadline,
        )
        data = payload.get("data")
        items = data.get("list") if isinstance(data, dict) else None
        if not isinstance(data, dict) or not isinstance(items, list):
            raise SpxError("SPX trả dữ liệu không hợp lệ.")
        for item in items:
            code = item.get("shipment_id") if isinstance(item, dict) else None
            if code not in batch_set:
                raise SpxError("SPX trả mã không khớp truy vấn hoặc thiếu dữ liệu đơn.")
            found[code] = _details(item)
        total = data.get("total")
        count = (
            data["count"]
            if type(data.get("count")) is int and data["count"] > 0
            else SEARCH_BATCH_SIZE
        )
        if (
            not items
            or type(total) is not int
            or page_no * count >= total
            or len(found) >= len(batch_set)
        ):
            break
        page_no += 1
    return found


def _query(root, codes, *, session=None):
    """Read bounded tracking results in batches; unresolved codes remain unknown."""
    codes = list(codes)
    if len(codes) > 3000 or any(
        not isinstance(code, str) or not TRACKING.fullmatch(code) for code in codes
    ):
        raise SpxError("Danh sách mã SPX không hợp lệ hoặc quá lớn.")
    codes = sorted(set(codes))
    if not codes:
        return {}
    config = load_config(root)
    headers = _build_headers(config)
    batches = [codes[i : i + SEARCH_BATCH_SIZE] for i in range(0, len(codes), SEARCH_BATCH_SIZE)]
    deadline = time.monotonic() + max(90, len(batches) * 15)
    statuses = {}
    if session is not None or len(batches) == 1:
        owned = session is None
        client = session or requests.Session()
        try:
            for batch in batches:
                statuses.update(_search_batch(client, headers, batch, deadline))
        finally:
            if owned:
                client.close()
    else:

        def run_batch(batch):
            with requests.Session() as client:
                return _search_batch(client, headers, batch, deadline)

        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(batches))) as pool:
            for result in pool.map(run_batch, batches):
                statuses.update(result)
    for code in codes:
        statuses.setdefault(
            code,
            {
                "state": "unknown",
                "label": "Không tìm thấy đơn trên SPX hoặc ngoài phạm vi trạm",
                "reason": "not_found",
            },
        )
    return statuses


def _details(data):
    flow, current = _flow_and_status(data)
    state = "returned" if flow == 2 and current == 6 else "other"
    label = "Return SOC Returned" if state == "returned" else f"SPX status {current}"
    if state == "returned":
        return {"state": state, "label": label, "display_status": current}
    # A matching event explains the numeric current status without inventing
    # a portal label or using a later unrelated scan as the order status.
    pending = list(data.get("tracking_list") or [])
    latest = None
    while pending:
        event = pending.pop()
        if not isinstance(event, dict):
            continue
        children = event.get("children")
        if isinstance(children, list):
            pending.extend(children)
        if (
            type(event.get("status")) is int
            and event["status"] == current
            and isinstance(event.get("message"), str)
            and type(event.get("timestamp")) is int
        ):
            if latest is None or event["timestamp"] > latest["timestamp"]:
                latest = event
    if latest is not None:
        message = " ".join(latest["message"].split())[:240]
        if message:
            label += f" — {message}"
    elif isinstance(data.get("current_station_name"), str):
        station = " ".join(data["current_station_name"].split())[:120]
        if station:
            label += f" — {station}"
    return {"state": state, "label": label, "display_status": current}


def _state(value):
    return value.get("state", "unknown") if isinstance(value, dict) else value


def _line(code, statuses):
    value = statuses.get(code, "unknown")
    label = value.get("label") if isinstance(value, dict) else None
    if not label:
        label = {
            "returned": "Return SOC Returned",
            "other": "Khác Return SOC Returned",
            "unknown": "Chưa xác minh",
        }.get(_state(value), "Chưa xác minh")
    return f"{code} | {label}"


def classify(sent, received, statuses):
    """Classify only verified SPX status results, leaving unknowns unresolved.

    ``statuses`` maps tracking number to ``returned``, ``other`` or ``unknown``.
    The mail workbook and its missing/extra lists are intentionally independent.
    """
    sent, received = set(sent), set(received)
    missing, extra, unknown = [], [], []
    for code in sorted(sent | received):
        status = _state(statuses.get(code, "unknown"))
        if status == "unknown":
            unknown.append(code)
        elif status == "returned":
            if code in sent and code not in received:
                missing.append(code)
        elif status == "other":
            if code in received:
                extra.append(code)
        else:
            raise ValueError("Invalid SPX status")
    return {"missing": missing, "extra": extra, "unknown": unknown}


def bot_message(sent, received, statuses):
    result = classify(sent, received, statuses)
    lines = [
        "Kiểm tra trạng thái SPX (chỉ thông báo trong bot):",
        f'- WH nhận thiếu: {len(result["missing"])} đơn Return SOC Returned nhưng chưa có trong file WH.',
    ]
    lines.extend(_line(code, statuses) for code in result["missing"])
    lines.append(
        f'- WH nhận dư: {len(result["extra"])} đơn có trong file WH nhưng trạng thái khác Return SOC Returned.'
    )
    lines.extend(_line(code, statuses) for code in result["extra"])
    if result["unknown"]:
        lines.append(
            f'- Chưa xác minh SPX: {len(result["unknown"])} đơn; không tự kết luận thiếu/dư.'
        )
        station_count = sum(
            isinstance(statuses.get(code), dict) and statuses[code].get("reason") == "station_scope"
            for code in result["unknown"]
        )
        if station_count:
            lines.append(
                f"  {station_count} đơn không tìm thấy trong phạm vi trạm của phiên SPX (200301007)."
            )
    return "\n".join(lines)


def check_message(root, sent, received):
    try:
        # Only investigate discrepancies from the original WH comparison.
        sent, received = set(sent), set(received)
        sent, received = sent - received, received - sent
        statuses = query(root, set(sent) | set(received))
        return bot_message(sent, received, statuses)
    except SpxError as error:
        return "Chưa xác minh trạng thái SPX: " + str(error)
    except Exception:
        # This optional notification must not invalidate a prepared mail/report
        # or expose arbitrary HTTP/credential-backend exception text.
        return (
            "Chưa xác minh trạng thái SPX do lỗi tra cứu. Phiếu và nội dung mail được giữ nguyên."
        )
