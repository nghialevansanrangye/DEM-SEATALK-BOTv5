"""Order Return checks for mismatches; retain only non-personal arrival evidence."""

import json
from datetime import datetime, timedelta, timezone

from . import wms_sessions

VN_TIME = timezone(timedelta(hours=7))


def inspect_rows(rows, code):
    records = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid Order Return row")
        numbers = row.get("lm_tracking_number_list") or []
        if not isinstance(numbers, list):
            raise ValueError("Invalid tracking list")
        if code != row.get("return_tn") and code not in numbers:
            continue
        stamp = row.get("real_arrival_time")
        if stamp not in (None, 0, "") and (type(stamp) is not int or not 0 < stamp < 4102444800):
            raise ValueError("Invalid arrival timestamp")
        records.append(
            {
                "inbound_id": row.get("inbound_id"),
                "task_status": row.get("task_status"),
                "arrival_time": stamp or None,
                "arrival_local": (
                    datetime.fromtimestamp(stamp, VN_TIME).strftime("%d/%m/%Y %H:%M:%S")
                    if stamp
                    else None
                ),
            }
        )
    return records


def query(transport, code):
    records, seen = [], set()
    for page in range(1, 101):
        response = transport.ri_report("search_asn", tracking=code, page=page)
        if not isinstance(response, dict) or response.get("error") or response.get("status") != 200:
            raise ValueError("Order Return unavailable")
        body = json.loads(response["body"])
        if type(body.get("retcode")) is not int or body["retcode"] != 0:
            raise ValueError("Order Return rejected query")
        data = body.get("data", {})
        rows = data.get("list")
        if not isinstance(rows, list) or len(rows) > 20:
            raise ValueError("Invalid Order Return list")
        # Observed API counters conflict with list; never use total=0 to discard rows.
        if not rows and data.get("total", 0) != 0:
            raise ValueError("Order Return counters conflict with empty list")
        signature = json.dumps(rows, sort_keys=True)
        if rows and signature in seen:
            raise ValueError("Repeated Order Return page")
        seen.add(signature)
        records.extend(inspect_rows(rows, code))
        if len(rows) < 20:
            return records
    raise ValueError("Incomplete Order Return pagination")


def check(codes):
    evidence = {code: {"records": [], "errors": []} for code in sorted(set(codes))}
    if not evidence:
        return {}
    for site in ("VNDL", "VNDB"):
        try:
            with wms_sessions.warehouse_scope(site):
                transport = wms_sessions.desktop_opener(site)
                if transport is None:
                    raise ValueError("No WMS session")
                for code, item in evidence.items():
                    try:
                        item["records"].extend(
                            dict(row, site=site) for row in query(transport, code)
                        )
                    except Exception:
                        item["errors"].append(site)
        except Exception:
            for item in evidence.values():
                if site not in item["errors"]:
                    item["errors"].append(site)
    for item in evidence.values():
        if any(row["arrival_time"] for row in item["records"]):
            item["state"] = "arrived"
        elif item["errors"] or not item["records"]:
            item["state"] = "unknown"
        else:
            item["state"] = "not_arrived"
    return evidence


def reconcile(sent, received, evidence):
    sent, received = set(sent), set(received)
    added = sorted(
        code for code in sent - received if evidence.get(code, {}).get("state") == "arrived"
    )
    final = received | set(added)
    return {
        "received": sorted(final),
        "added_from_wms": added,
        "missing": sorted(sent - final),
        "extra": sorted(final - sent),
        "unknown": sorted(
            code
            for code in sent ^ received
            if evidence.get(code, {}).get("state") not in ("arrived", "not_arrived")
        ),
    }


def email_body(day, sent_count, received_count, missing, extra, unknown=()):
    return (
        f"Dear team Mega SOC Đà Nẵng,\n\n"
        f"Kho VND xác nhận danh sách đơn hàng đã nhận bàn giao ngày {day:%d.%m.%Y}\n"
        f"- Tổng số đơn đã nhận: {received_count}/{sent_count} đơn\n\n"
        f"- Danh sách đơn WH nhận thiếu so với file bàn giao: {len(missing)}\n"
        + "\n".join(missing)
        + "\n\n"
        + f"- Danh sách đơn WH nhận dư so với file bàn giao: {len(extra)}\n"
        + "\n".join(extra)
        + ("\n\n- Các mã chưa xác minh trạng thái hệ thống (kết quả theo bảng đối soát đã xác nhận):\n"
           + "\n".join(sorted(set(unknown))) if unknown else "")
        + "\n\nChi tiết ở file đính kèm.\n\nThanks, best Regards!"
    )
