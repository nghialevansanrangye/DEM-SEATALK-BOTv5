"""Explicitly staged RI processing. No credentials, automatic POST retries or basket close.

SQLite receipts are committed BEFORE each write. An ambiguous write blocks replay;
accepted writes can be resumed. Task reservations span actors and draft lifetimes.
"""

from contextlib import closing, nullcontext, ExitStack
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, NoReturn
from urllib.error import HTTPError

from . import wms_sessions, performance, qc_repository
from .commands import CommandError

request_actor = ContextVar("ri_qc_actor", default="desktop")
_LOCK = threading.Lock()
_RUNS: dict[tuple[str, str], threading.Event] = {}
_BATCHES: dict[tuple[str, str], dict[str, Any]] = {}


class QcStopped(Exception):
    pass


class WmsListChanged(CommandError):
    def __init__(self):
        super().__init__('qc_list_changed', 'Danh sách WMS thay đổi khi đọc; hãy thử lại.')


class ReceivingPending(CommandError):
    def __init__(self, message):
        super().__init__('qc_receiving_pending', message)


class WmsReadInterrupted(CommandError):
    def __init__(self, area, action):
        super().__init__(
            "qc_read_interrupted", "Mất phản hồi đọc WMS tại " + area + "/" + action + "."
        )


def fail(message: str) -> NoReturn:
    raise CommandError("qc_failed", message)


class WmsRejected(CommandError):
    def __init__(self, area, action, retcode, message=''):
        self.retcode = retcode
        self.wms_message = ' '.join(str(message or '').split())[:600]
        text = re.sub(r'[_\s]+', ' ', str(message).lower())
        self.date_error = area == 'riqc' and action == 'save_qc_batch' and retcode == -200001 and (
            'grpc error: invalid parameter' in text or
            'lifecycle is not equal to expiration date - production date' in text or
            any(field in text for field in ('production date', 'expiration date', 'lifecycle'))
            and any(reason in text for reason in ('required', 'must not be empty', 'cannot be empty', 'invalid'))
        )
        detail = (
            " (rổ có thể đã đầy/đóng, sai loại hàng hoặc item không nhận được vào rổ này)"
            if area == "receiving" and action == "save_received_item" and retcode == -260019
            else ""
        )
        description = f"WMS trả mã lỗi {retcode} tại {area}/{action}.{detail}"
        if self.wms_message:
            description += ' ' + self.wms_message
        super().__init__("qc_wms_rejected", description)


def integer(value, label, minimum=0):
    if type(value) is not int or value < minimum:
        fail("WMS trả dữ liệu không hợp lệ: " + label)
    return value


def sku_barcodes(*records):
    """Collect explicit WMS barcode fields without changing leading zeroes."""
    codes = []

    def add(value):
        if isinstance(value, (list, tuple)):
            for code in value:
                add(code)
        elif isinstance(value, str):
            for code in re.split(r"[,;|\r\n]+", value):
                code = code.strip().upper()
                if code and code not in ("NONE", "NULL", "NAN") and code not in codes:
                    codes.append(code)
        elif type(value) is int and value >= 0:
            add(str(value))

    for record in records:
        for field in (
            "barcode",
            "upc",
            "upc_code",
            "upc_barcode",
            "upc_barcode1",
            "upc_barcode2",
            "upc_barcode3",
            "upc_barcode4",
            "upc_barcode5",
            "upc_code_list",
            "upc_barcodes",
            "barcode_list",
            "pms_barcode_list",
            "barcode_no",
            "wms_upc",
            "wms_upc1",
            "wms_upc2",
            "bar_code",
            "ean",
            "gtin",
            "upc_list",
            "barcodes",
            "upc_codes",
        ):
            add(record.get(field))
    return codes


def outbound_barcode_matches(api, awb, code, order, site):
    """Read outbound aliases only after verifying the exact tracking number."""
    now = int(time.time())
    data = call(api, "salesorder", "search_order", body={
        "second_search_key": awb, "beg_ctime": now - 365 * 86400,
        "end_ctime": now, "pageno": 1, "count": 20, "is_get_total": 0,
    })
    items = data.get("list")
    if not isinstance(items, list) or any(not isinstance(i, dict) for i in items):
        fail("Danh sách outbound không hợp lệ.")
    if integer(data.get("total"), "total") != len(items):
        fail("Kết quả outbound chưa đầy đủ; chưa đối chiếu UPC.")
    exact = [i for i in items if i.get("lm_tracking_number") == awb]
    if not exact:
        return []
    ids = {i.get("order_number") for i in exact}
    if len(ids) != 1:
        fail("Vận đơn khớp nhiều outbound; chưa tự đối chiếu UPC.")
    ob = next(iter(ids))
    if not isinstance(ob, str) or not re.fullmatch(r"OB" + site + r"\d+", ob):
        fail("Outbound không khớp kho đang QC.")
    data = call(api, "salesorder", "search_sku_list", params={"order_number": ob})
    items = data.get("list")
    if (not isinstance(items, list) or any(not isinstance(i, dict) for i in items)
            or integer(data.get("total"), "total") != len(items)):
        fail("Danh sách SKU outbound chưa đầy đủ.")
    candidates = {i.get("sku_id") for i in items if code in sku_barcodes(i)}
    if candidates - set(order["skus"]):
        fail("UPC thuộc SKU ngoài đơn QC; chưa cộng số lượng.")
    return sorted(candidates)


def resolved_barcodes(api, sku, *records):
    # Use only barcode fields already returned for this order; no catalog lookup.
    return sku_barcodes(*records)


def barcode_candidates(data, order):
    """Validate the complete response before choosing any SKU in this order."""

    def check_context(record):
        for field, expected in (
            ("task_id", order["task"]),
            ("asn", order["asn"]),
            ("inbound_id", order["asn"]),
        ):
            if record.get(field) not in (None, "", expected):
                fail("WMS trả mã hàng của đơn khác; chưa cộng số lượng.")

    check_context(data)
    if "list" in data:
        items = data["list"]
    elif "sku_info" in data:
        items = [data["sku_info"]]
    elif data:
        items = [data]
    else:
        items = []
    if (
        not isinstance(items, list)
        or len(items) > 2000
        or any(not isinstance(item, dict) for item in items)
        or ("total" in data and integer(data["total"], "total") != len(items))
    ):
        fail("WMS trả danh sách mã hàng chưa đầy đủ; chưa cộng số lượng.")
    matches = []
    for item in items:
        check_context(item)
        sku = item.get("sku_id", item.get("sku"))
        if (
            not isinstance(sku, str)
            or not re.fullmatch(r"\d+_\d+", sku)
            or ("sku_id" in item and "sku" in item and item["sku"] != sku)
        ):
            fail("WMS trả SKU không rõ ràng; chưa cộng số lượng.")
        abnormal = item.get("is_abnormal", 0)
        if (
            type(abnormal) not in (int, bool, str)
            or abnormal not in (0, 1, "0", "1")
            or item.get("is_using_unit", False) is not False
        ):
            fail("SKU cần kiểm tra bổ sung trên WMS; chưa cộng số lượng.")
        if sku in order["skus"] and abnormal in (0, "0") and sku not in matches:
            matches.append(sku)
    return matches, bool(items)


def preview_sku_details(api, task, skus):
    """Bounded parallel reads using separate read-only transports, never writes."""

    def read(connection, sku):
        return call(connection, "riqc", "get_qc_sku_info", params={"task_id": task, "sku_id": sku})

    factory = getattr(api, "qc_preview_session", None)
    if len(skus) < 2 or not callable(factory):
        return {sku: read(api, sku) for sku in skus}
    count = min(3, len(skus))
    # Create children on the scope-owning thread before starting readers.
    with ExitStack() as stack:
        connections = [stack.enter_context(factory()) for _ in range(count)]

        def batch(index):
            return {sku: read(connections[index], sku) for sku in skus[index::count]}

        with ThreadPoolExecutor(max_workers=count) as pool:
            batches = list(pool.map(batch, range(count)))
        return {sku: info for batch_result in batches for sku, info in batch_result.items()}


def qc_dates(info):
    """Keep WMS timestamps unchanged, including explicit zero values.

    Never convert timezone, infer shelf life, or manufacture a missing date.
    Defaults also keep pre-upgrade drafts (which only allowed empty dates) usable.
    """
    dates = {}
    for field in ("production_date", "expiration_date"):
        value = info.get(field)
        if value is not None:
            integer(value, field)
        dates[field] = value
    return dates


def qc_date_payload(info, *, correct=False):
    """Submit WMS values first; normalize dates only after a rejected QC."""
    dates = qc_dates(info)
    lifecycle = integer(info.get('lifecycle', 0), 'lifecycle')
    if not correct:
        return dict(dates, lifecycle=lifecycle)
    # WMS uses numeric zero for unset dates. Support older drafts with null/missing
    # fields at this boundary, then apply every fallback rule to numeric values.
    dates = {field: 0 if value is None else value for field, value in dates.items()}
    start, end = dates['production_date'], dates['expiration_date']
    if start == 0 and end == 0:
        lifecycle = lifecycle or 1095
        today = datetime.now(timezone(timedelta(hours=7))).replace(
            hour=0, minute=0, second=0, microsecond=0)
        start = int(today.timestamp())
        return dict(production_date=start, expiration_date=start + lifecycle * 86400,
                    lifecycle=lifecycle)
    if start > 0 and lifecycle > 0:
        return dict(dates, expiration_date=start + lifecycle * 86400,
                    lifecycle=lifecycle)
    if start == 0 and end > 0 and lifecycle > 0:
        start = end - lifecycle * 86400
        if start <= 0:
            fail('Không tính được NSX hợp lệ từ HSD và Lifecycle.')
        return dict(dates, production_date=start, lifecycle=lifecycle)
    if start == 0 or end == 0:
        fail('NSX hoặc HSD bằng 0 và Lifecycle bằng 0; chưa đủ dữ liệu tính ngày QC.')
    days, remainder = divmod(end - start, 86400)
    if days <= 0 or remainder:
        fail('NSX/HSD không hợp lệ: HSD phải sau NSX và chênh lệch nguyên ngày.')
    return dict(dates, lifecycle=lifecycle or days)


def call(api, area, action, *, params=None, body=None):
    try:
        result = api.ri_qc_request(area, action, params=params, body=body)
    except Exception as error:
        if area == "salesorder":
            if isinstance(error, HTTPError):
                fail(f"Tra outbound bị WMS từ chối HTTP {error.code}; chưa xác minh được UPC.")
            if isinstance(error, TimeoutError):
                fail("Tra outbound quá thời gian; chưa xác minh được UPC. Thử quét lại.")
            safe_messages = {
                "Không kết nối được API WMS. Kiểm tra mạng.",
                "API WMS không trả JSON hợp lệ.",
                "Chưa kết nối đúng kho WMS.",
                "API RI không được hỗ trợ.",
                "Phiên tra đơn chỉ được đọc thông tin QC.",
            }
            if isinstance(error, ValueError) and str(error) in safe_messages:
                fail("Tra outbound: " + str(error))
        if body is None and action.startswith(("get_", "search_", "check_", "scan_")):
            raise WmsReadInterrupted(area, action) from None
        fail("Không nhận được phản hồi WMS tại " + area + "/" + action + ".")
    if isinstance(result, dict) and type(result.get("retcode")) is int and result["retcode"] != 0:
        raise WmsRejected(area, action, result["retcode"], result.get('message', ''))
    if (
        not isinstance(result, dict)
        or type(result.get("retcode")) is not int
        or result["retcode"] != 0
        or not isinstance(result.get("data"), dict)
    ):
        fail("WMS chưa xác nhận thành công tại " + area + "/" + action + ".")
    return result["data"]


def rows(api, area, action, params):
    result, expected = [], None
    for page in range(1, 101):
        data = call(api, area, action, params={**params, "pageno": page, "count": 20})
        total = integer(data.get("total"), "total")
        items = data.get("list")
        if (
            total > 2000
            or not isinstance(items, list)
            or any(not isinstance(i, dict) for i in items)
        ):
            fail("Danh sách WMS quá lớn hoặc không hợp lệ.")
        if expected is not None and total != expected:
            raise WmsListChanged()
        expected = total
        result.extend(items)
        if len(result) == total:
            return result
        if not items or len(result) > total:
            fail("Phân trang WMS không đầy đủ.")
    fail("Vượt giới hạn phân trang WMS.")


initialize = qc_repository.initialize


class Flow:
    def __init__(self, cx, owner, actor, draft, saved_data=None):
        self.cx, self.owner, self.actor, self.draft = cx, owner, actor, draft
        self.saved_data = saved_data
        self.repository = qc_repository.QcRepository(cx, owner, actor)
        self.run_order_ids = None
        self._last_progress_save = float("-inf")
        filename = cx.execute("PRAGMA database_list").fetchone()[2]
        self.data_dir = Path(filename).parent if filename else None

    def save(self, *, history=True):
        merged, self.saved_data = self.repository.save(
            self.draft, self.saved_data, run_order_ids=self.run_order_ids, history=history
        )
        if self.run_order_ids is None:
            self.draft.clear()
            self.draft.update(merged)
        else:
            self.draft["revision"] = merged["revision"]

    def receipt(self, key):
        return self.cx.execute(
            "SELECT payload,response FROM ri_qc_receipts WHERE site=? AND step=?",
            (self.draft["site"], key),
        ).fetchone()

    def has_writes(self, order):
        return qc_repository.has_writes(self.cx, self.draft["site"], order)

    def received_quantity(self, api, body):
        working = rows(api, "receiving", "get_working_list", {"device_id": body["device_id"]})
        matches = [
            r
            for r in working
            if r.get("inbound_id") == body["inbound_id"] and r.get("sku_id") == body["sku_id"]
        ]
        if len(matches) > 1:
            fail("Danh sách rổ trùng ASN/SKU; không suy đoán kết quả Receiving.")
        return integer(matches[0].get("receive_qty"), "receive_qty") if matches else 0

    def reconcile_receive(self, api, order, key, body):
        baseline = order.get("receive_baselines", {}).get(key)
        if type(baseline) is not int:
            return None
        self.progress("đối chiếu kết quả Receiving trong rổ")
        actual = self.received_quantity(api, body)
        call(api, "receiving", "select_receiving_asn", body={"inbound_id": body["inbound_id"]})
        pending = rows(
            api,
            "receiving",
            "get_to_receive_item_list",
            {"inbound_id": body["inbound_id"], "sku_id": body["sku_id"], "qc_item_no": ""},
        )
        if actual != baseline + body["qty"]:
            return None
        if any(
            r.get("item_no") == body["item_no"]
            and integer(r.get("receivable_qty"), "receivable_qty") != 0
            for r in pending
        ):
            return None
        result = {"is_item_all_received": True, "reconciled_from_wms": True}
        with self.cx:
            self.cx.execute(
                "UPDATE ri_qc_receipts SET response=? WHERE site=? AND step=? AND response IS NULL",
                (json.dumps(result), self.draft["site"], key),
            )
        return result

    def write(self, api, area, action, key, body):
        payload = json.dumps(body, sort_keys=True, ensure_ascii=False)
        previous = self.receipt(key)
        if previous:
            if previous[0] != payload:
                fail("Nội dung bước đã ghi thay đổi: " + key)
            if previous[1] is None:
                fail(
                    "Bước " + key + " chưa rõ kết quả. Cần đối chiếu WMS trước; bot không gửi lại."
                )
            return json.loads(previous[1])
        self.progress(
            {"riqc": "QC", "judge": "Judging", "receiving": "Receiving"}[area] + " · " + action
        )
        with self.cx:
            self.cx.execute(
                "INSERT INTO ri_qc_receipts VALUES(?,?,?,NULL)", (self.draft["site"], key, payload)
            )
        try:
            result = call(api, area, action, body=body)
        except WmsRejected as error:
            # Keep the write blocked. A nonzero code alone does not establish
            # that retrying this particular endpoint is idempotent.
            with self.cx:
                self.cx.execute(
                    "INSERT OR REPLACE INTO ri_qc_errors VALUES(?,?,?)",
                    (self.draft["site"], key, error.retcode),
                )
            raise
        except CommandError:
            if area != "receiving" or action != "save_received_item":
                raise
            order = getattr(self, "active_order", None)
            result = self.reconcile_receive(api, order or {}, key, body)
            if result is None:
                raise
        with self.cx:
            self.cx.execute(
                "UPDATE ri_qc_receipts SET response=? WHERE site=? AND step=?",
                (json.dumps(result), self.draft["site"], key),
            )
        return result

    def progress(self, stage):
        event = _RUNS.get((self.owner, self.actor))
        if event is not None and event.is_set():
            raise QcStopped()
        if getattr(self, "active_order", None) is not None:
            self.active_order["progress"] = "Đang " + stage
            now = time.monotonic()
            if now - self._last_progress_save >= 0.5:
                self.save(history=False)
                self._last_progress_save = now

    def show(self):
        d = self.draft
        lines = [f"QC {d['site']} — {d['state']} — {len(d['orders'])} vận đơn"]
        for awb, order in d["orders"].items():
            lines.append(awb)
            for sku, info in order["skus"].items():
                entries = [e for e in order["entries"] if e["sku"] == sku]
                declared = ", ".join(f"{e['kind']} {e['qty']}" for e in entries) or "chưa khai báo"
                lines.append(f"• {sku} | {info['name']} | SL {info['qty']} | {declared}")
        if d.get("baskets"):
            lines.append("Rổ Good: " + d["baskets"][0] + "; Dame: " + d["baskets"][1])
        return "\n".join(lines)

    def resolve_barcode(self, api, awb, code):
        """Resolve a scanned alias inside this QC task; never search other orders."""
        order = self.draft["orders"].get(awb)
        if not order or order.get("done"):
            fail("Đơn không còn chờ kiểm SKU; quét lại vận đơn cần kiểm.")
        matches = [
            sku
            for sku, info in order["skus"].items()
            if code == sku or code in info.get("barcodes", [])
        ]
        has_candidates = False
        if not matches and not order.get('needs_arrival'):
            # Reuse the saved task. Only fall back after an empty/unresolved
            # lookup, never after ambiguity, a conflicting SKU or transport error.
            for action in ("scan_sku_id", "get_qc_sku_info"):
                try:
                    data = call(
                        api,
                        "riqc",
                        action,
                        params={"task_id": order["task"], "sku_id": code},
                    )
                except WmsRejected as error:
                    if error.retcode != 3040000:
                        raise
                    continue
                matches, has_candidates = barcode_candidates(data, order)
                if has_candidates:
                    break
        if not matches and not has_candidates:
            try:
                matches = outbound_barcode_matches(api, awb, code, order, self.draft["site"])
            except CommandError:
                # Outbound is optional evidence, never a prerequisite for Return QC.
                # Do not cache the code or change the Return draft on lookup failure.
                return {"status": "unavailable", "awb": awb, "code": code,
                        "message": "Return chưa xác minh được UPC; nguồn Outbound bổ sung không khả dụng. Có thể quét mã SKU trong đơn Return để tiếp tục."}
        status = "matched" if len(matches) == 1 else "ambiguous" if matches else "unmatched"
        result = {"status": status, "awb": awb, "code": code}
        if len(matches) == 1:
            sku = matches[0]
            result["sku"] = sku
            codes = order["skus"][sku].setdefault("barcodes", [])
            if code != sku and code not in codes:
                codes.append(code)
                self.save()
        return result

    def preview(self, api, awbs, default_good=False):
        d = self.draft
        additions = {}
        for awb in awbs:
            if awb in d["orders"]:
                order = d["orders"][awb]
                if order.get("needs_arrival"):
                    continue
                if not order.get("done") and not self.has_writes(order):
                    refreshed = {}
                    for sku in order["skus"]:
                        info = call(
                            api,
                            "riqc",
                            "get_qc_sku_info",
                            params={"task_id": order["task"], "sku_id": sku},
                        )
                        if info.get("sku_id") != sku:
                            fail("Dữ liệu UPC không khớp SKU trong đơn.")
                        refreshed[sku] = (resolved_barcodes(api, sku, info),
                                          dict(qc_dates(info), lifecycle=integer(info.get("lifecycle"), "lifecycle")))
                    for sku, (codes, dates) in refreshed.items():
                        order["skus"][sku]["barcodes"] = list(
                            dict.fromkeys(order["skus"][sku].get("barcodes", []) + codes)
                        )
                        order["skus"][sku].update(dates)
                    order["barcode_version"] = 4
                    self.save()
                continue
            if re.fullmatch(r"RI(?:VNDL|VNDB)[0-9]+", awb):
                # ASN is already the search key; return_tn is a different identifier.
                asn = awb
            else:
                try:
                    found = rows(api, "riqc", "scan_sheet_id", {"sheet_id": awb})
                except WmsRejected:
                    found = []
                if not found:
                    from .qc_arrival import preview
                    additions[awb] = preview(api, awb, d['site'], default_good)
                    continue
                if len(found) != 1 or str(found[0].get("return_tn") or "").upper() != awb:
                    fail(awb + ": không xác định được duy nhất ASN.")
                asn = found[0].get("asn", "")
            if not asn.startswith("RI" + d["site"]):
                detected = re.match(r"RI(VNDL|VNDB)", asn)
                actual = detected.group(1) if detected else "chưa xác định"
                fail(awb + ": SAI KHO — đơn thuộc " + actual + "; đang chọn " + d["site"] + ".")
            try:
                meta = call(api, "riqc", "search_asn", params={"asn": asn})
            except WmsRejected:
                meta = {}
            if not meta.get('task_id'):
                from .qc_arrival import preview
                additions[awb] = preview(api, awb, d['site'], default_good)
                continue
            task = meta.get("task_id", "")
            if not task.startswith("QC" + d["site"]):
                detected = re.match(r"QC(VNDL|VNDB)", task)
                if detected:
                    fail(
                        awb
                        + ": SAI KHO — task QC thuộc "
                        + detected.group(1)
                        + "; đang chọn "
                        + d["site"]
                        + "."
                    )
                fail(awb + ": task QC không hợp lệ tại kho " + d["site"] + ".")
            if meta.get("check_config") or meta.get("must_return_reason"):
                fail(awb + ": có yêu cầu QC bổ sung; cần xử lý trên WMS.")
            work = rows(api, "riqc", "get_qc_work_list", {"task_id": task})
            if not work or any(integer(i.get("qc_qty"), "qc_qty") != 0 for i in work):
                fail(awb + ": đã QC hoặc không có SKU chờ QC; chưa thêm vào lượt mới.")
            sku_ids = [item.get("sku_id", "") for item in work]
            if any(
                not isinstance(sku, str) or not re.fullmatch(r"\d+_\d+", sku) for sku in sku_ids
            ) or len(set(sku_ids)) != len(sku_ids):
                fail(awb + ": SKU trùng hoặc không hợp lệ.")
            details = preview_sku_details(api, task, sku_ids)
            skus = {}
            for item in work:
                sku = item.get("sku_id", "")
                if not re.fullmatch(r"\d+_\d+", sku) or sku in skus:
                    fail(awb + ": SKU trùng hoặc không hợp lệ.")
                info = details[sku]
                if info.get("sku_id") != sku or info.get("is_using_unit") is not False:
                    fail(awb + ": SKU cần quét UID hoặc dữ liệu không khớp.")
                skus[sku] = {
                    "name": str(item.get("sku_name", "")),
                    "qty": integer(info.get("receivable_qty"), "receivable_qty", 1),
                    "barcodes": resolved_barcodes(api, sku, info, item),
                    "images": list(
                        dict.fromkeys(
                            url
                            for url in (info.get("sku_images") or item.get("sku_images") or [])
                            if isinstance(url, str) and url.startswith("https://")
                        )
                    )[:10],
                    "lifecycle": integer(info.get("lifecycle"), "lifecycle"),
                    **qc_dates(info),
                }
            additions[awb] = {
                "asn": asn,
                "task": task,
                "skus": skus,
                "entries": [],
                "barcode_version": 4,
                "scan_token": uuid.uuid4().hex,
                "return_reason": integer(meta.get("actual_return_reason"), "actual_return_reason"),
            }
            if default_good:
                additions[awb]["entries"] = [
                    dict(
                        sku=sku, qty=info["qty"], kind="good", quality=0, qc_note="", judge_note=""
                    )
                    for sku, info in skus.items()
                ]
        all_orders = list(d["orders"].values()) + list(additions.values())
        if len({o["task"] for o in all_orders}) != len(all_orders):
            fail("Hai vận đơn cùng task QC; cần xử lý riêng để tránh ghi trùng.")
        d["orders"].update(additions)
        if additions and d["state"] == "done":
            d["state"] = "running"
        self.save()
        return (
            self.show()
            + "\nKhai báo từng SKU bằng qc good / qc dame, rồi qc chạy <rổ Good> <rổ Dame>."
        )

    def replace_sku(self, args):
        awb, sku = args["awb"].upper(), args["sku"]
        order = self.draft["orders"].get(awb)
        if not order or sku not in order["skus"]:
            fail("SKU không thuộc vận đơn đã tra.")
        good, damage = int(args["good"]), int(args["damage"])
        if good < 0 or damage < 0 or good + damage != order["skus"][sku]["qty"]:
            fail("Tổng Good + Dame phải bằng SL WMS.")
        if self.has_writes(order):
            prefixes = (order['task'] + '/', order['asn'] + '/')
            steps = [r[0] for r in self.cx.execute(
                'SELECT step FROM ri_qc_receipts WHERE site=?', (self.draft['site'],)
            ) if r[0].startswith(prefixes)]
            if any(not step.startswith(order['task'] + '/qc/') or
                   step.startswith(order['task'] + '/qc/' + sku + '/') for step in steps):
                fail("SKU đã ghi WMS; không thể sửa khai báo trong DEM.")
        entries = [e for e in order["entries"] if e["sku"] != sku]
        if good:
            entries.append(
                dict(sku=sku, qty=good, kind="good", quality=0, qc_note="", judge_note="")
            )
        if damage:
            notes = args["raw_text"].split("|")
            degree = {str(n * 10): n for n in range(1, 11)}.get(args["degree"])
            if (
                degree is None
                or args["cause"] not in ("wh", "3pl")
                or len(notes) != 3
                or any(not note.strip() or note.strip() == "-" for note in notes[1:])
            ):
                fail("Điền đủ mức hư hỏng và hai remark.")
            entries.append(
                dict(
                    sku=sku,
                    qty=damage,
                    kind=args["cause"],
                    quality=1,
                    damage_type=5 if args["cause"] == "wh" else 6,
                    damage_degree=degree,
                    qc_note=notes[1].strip(),
                    judge_note=notes[2].strip(),
                )
            )
        order["entries"] = entries
        self.save()
        return "Đã lưu đủ Good/Dame cho SKU " + sku + "."

    def declare(self, args, damage):
        awb, sku, qty = args["awb"].upper(), args["sku"], int(args["qty"])
        order = self.draft["orders"].get(awb)
        if not order or sku not in order["skus"]:
            fail("SKU không thuộc vận đơn đã tra. Dùng qc danh sách để kiểm tra.")
        if qty < 1:
            fail("Số lượng phải lớn hơn 0.")
        entry = {
            "sku": sku,
            "qty": qty,
            "kind": "good",
            "quality": 0,
            "qc_note": "",
            "judge_note": "",
        }
        if damage:
            notes = args["raw_text"].split("|")
            if len(notes) != 3 or not all(n.strip() for n in notes[1:]):
                fail("Điền đủ ghi chú QC | ghi chú Judging.")
            # UI bands 1..10; commands retain their upper-bound percent values.
            degree = {str(code * 10): code for code in range(1, 11)}.get(args["degree"])
            if degree is None:
                fail("Chọn mức hư hỏng 10, 20, 30, 40, 50, 60, 70, 80, 90 hoặc 100.")
            entry.update(
                kind=args["cause"],
                quality=1,
                damage_type=5 if args["cause"] == "wh" else 6,
                damage_degree=degree,
                qc_note=notes[1].strip(),
                judge_note=notes[2].strip(),
            )
        # Repeating the same classification replaces its quantity, never adds it twice.
        entries = [e for e in order["entries"] if (e["sku"], e["kind"]) != (sku, entry["kind"])]
        if sum(e["qty"] for e in entries if e["sku"] == sku) + qty > order["skus"][sku]["qty"]:
            fail("Tổng Good + Dame vượt số lượng SKU trong đơn.")
        entries.append(entry)
        if self.has_writes(order) and entries != order["entries"]:
            order.setdefault("submitted_entries", order["entries"])
            order["local_edit"] = True
        order["entries"] = entries
        self.save()
        return self.show()

    def run(self, api, baskets):
        d = self.draft
        self.run_order_ids = set(d["orders"])
        if d["orders"] and all(o.get("done") for o in d["orders"].values()):
            return "Tất cả đơn đã vào rổ thành công; không chạy lại."
        for quality, label in ((0, "Good"), (1, "Dame")):
            needed = any(
                e["quality"] == quality
                for o in d["orders"].values()
                if not o.get("done")
                for e in o.get("entries", [])
            )
            if needed and not re.fullmatch(r"RIB[A-Z0-9_-]+", baskets[quality]):
                fail("Nhập rổ " + label + " cho hàng trong lượt.")
        if baskets[0] == baskets[1]:
            fail("Rổ Good và Dame phải khác nhau.")
        if len(baskets) > 2 and baskets[2] and not re.fullmatch(r"RIB[A-Z0-9_-]+", baskets[2]):
            fail("Mã rổ phụ không hợp lệ.")
        if not d["orders"]:
            fail("Chưa có vận đơn.")
        errors = {}
        d.update(state="running", baskets=baskets)
        self.save()
        failed = set()
        receive_failed: set[str] = set()
        retryable_receiving: set[str] = set()
        stages = deque(
            [
                ("qc", "QC", "Chờ Judging"),
                ("judge", "Judging", "Chờ Receiving"),
                ("receiving", "Receiving", "Đã Receiving"),
            ]
        )
        retry_round = 0
        while stages:
            queued_stage, label, next_status = stages.popleft()
            retry = queued_stage == "receiving_retry"
            stage = "receiving" if retry else queued_stage
            if retry and receive_failed:
                retry_round += 1
                event = _RUNS.get((self.owner, self.actor), threading.Event())
                if event.wait(min(30, 2 * retry_round)):
                    d["state"] = "paused"
                    self.save()
                    return "Đã dừng. Các bước thành công được giữ; bấm Run để tiếp tục."
            for awb, order in d["orders"].items():
                if (
                    order.get("done")
                    or stage in order.get("completed_stages", [])
                    or (retry and awb not in receive_failed)
                    or (not retry and awb in failed)
                ):
                    continue
                try:
                    self.active_order = order
                    order.pop("error", None)
                    self.progress(label + " · kiểm tra")
                    for attempt in range(3):
                        try:
                            with (
                                performance.measure(self.data_dir, "qc." + stage + "." + d["site"])
                                if self.data_dir is not None
                                else nullcontext()
                            ):
                                self.run_order(api, baskets, awb, order, stage=stage)
                            break
                        except WmsReadInterrupted:
                            if attempt == 2:
                                raise
                            self.progress(f"{label} · kết nối lại · lần {attempt + 1}/2")
                            event = _RUNS.get((self.owner, self.actor), threading.Event())
                            if event.wait(0.5 * (attempt + 1)):
                                raise QcStopped()
                except QcStopped:
                    order["progress"] = "Đã dừng · Bấm Run để tiếp tục"
                    d["state"] = "paused"
                    self.save()
                    return "Đã dừng. Các bước thành công được giữ; bấm Run để tiếp tục."
                except CommandError as error:
                    order["error"] = str(error)
                    order["progress"] = "Lỗi · " + order.get("progress", "")
                    failed.add(awb)
                    errors[awb] = awb + ": " + str(error)
                    order['retry_receiving_list'] = stage == 'receiving' and isinstance(
                        error, (WmsListChanged, WmsReadInterrupted, WmsRejected, ReceivingPending))
                    if stage == "receiving":
                        if order['retry_receiving_list']:
                            retryable_receiving.add(awb)
                            order['progress'] = 'Chờ lượt vào box · tự thử lại'
                        else:
                            # Validation/ambiguous writes require reconciliation, not blind replay.
                            retryable_receiving.discard(awb)
                else:
                    order.pop('retry_receiving_list', None)
                    failed.discard(awb)
                    retryable_receiving.discard(awb)
                    errors.pop(awb, None)
                    order.setdefault("completed_stages", []).append(stage)
                    if stage == "receiving":
                        order["done"] = True
                    order["progress"] = next_status
                    order.pop("error", None)
                self.save()
            if stage == 'receiving' and retryable_receiving and not getattr(self, 'defer_receiving_retry', False):
                receive_failed = set(retryable_receiving)
                stages.append(("receiving_retry", "Receiving · đang chờ thử lại", "Đã Receiving"))
        d["state"] = "paused" if errors else "done"
        self.save()
        if errors:
            fail(
                "Đã giữ các bước thành công. Bấm Run để tiếp tục đơn chưa xong; bước chưa rõ kết quả cần đối chiếu WMS:\n"
                + "\n".join(errors.values())
            )
        return f"Đã hoàn tất {len(d['orders'])} vận đơn: QC → Judging → Receiving. Bạn tự đóng rổ."

    def run_selected(self, api, baskets, workers=1):
        if workers == 1:
            return self.run(api, baskets)
        from .qc_parallel import run
        return run(self, api, baskets, workers)

    def run_order(self, api, baskets, awb, o, stage=None):
        d = self.draft
        if o.get('needs_arrival'):
            if o.get('local_edit'):
                fail('Khai báo đã sửa sau khi ghi WMS; kiểm tra lại đơn trước khi Arriving.')
            for sku, info in o['skus'].items():
                if sum(e['qty'] for e in o['entries'] if e['sku'] == sku) != info['qty']:
                    fail(awb + ' / ' + sku + ': cần khai báo đủ Good + Dame trước khi chạy.')
            from .qc_arrival import admit
            admit(self, api, awb, o)
        for info in o['skus'].values():
            qc_date_payload(info)
        for o in [o]:
            if o.get("local_edit"):
                fail("Khai báo đã sửa sau khi ghi WMS; xử lý đơn này trực tiếp trên WMS.")
            # An unknown outcome blocks only this order, never another order.
            for prefix in (o["task"] + "/", o["asn"] + "/"):
                uncertain = self.cx.execute(
                    "SELECT step FROM ri_qc_receipts WHERE site=? AND substr(step,1,?)=? AND response IS NULL LIMIT 1",
                    (d["site"], len(prefix), prefix),
                ).fetchone()
                if uncertain:
                    if stage == 'receiving' and '/receive/' in uncertain[0]:
                        # Each receiving item reconciles its own receipt. An error
                        # on one item must not prevent other SKUs from proceeding.
                        continue
                    rejection = self.cx.execute(
                        "SELECT retcode FROM ri_qc_errors WHERE site=? AND step=?",
                        (d["site"], uncertain[0]),
                    ).fetchone()
                    if "/receive/" in uncertain[0]:
                        sent = json.loads(self.receipt(uncertain[0])[0])
                        if self.reconcile_receive(api, o, uncertain[0], sent) is not None:
                            continue
                    if rejection:
                        if ("/qc/" in uncertain[0] and rejection[0] == -200001
                                and o.get('qc_date_failures', {}).get(uncertain[0], False)
                                and uncertain[0] not in o.get('qc_date_retry_steps', [])):
                            sent = json.loads(self.receipt(uncertain[0])[0])
                            # Retry only a changed date payload, after live quantities
                            # prove that every accepted write is still accounted for.
                            info = o['skus'].get(sent.get('sku_id'))
                            corrected = qc_date_payload(info, correct=True) if info is not None else None
                            if corrected is not None and any(
                                sent.get(field) != value for field, value in corrected.items()
                            ):
                                current = rows(
                                    api, "riqc", "get_qc_work_list", {"task_id": o["task"]}
                                )
                                expected = {sku: [0, 0] for sku in o["skus"]}
                                for entry in o["entries"]:
                                    receipt = self.receipt(
                                        o["task"] + "/qc/" + entry["sku"] + "/" + entry["kind"]
                                    )
                                    if receipt and receipt[1] is not None:
                                        expected[entry["sku"]][entry["quality"]] += entry["qty"]
                                if (
                                    len(current) == len(expected)
                                    and {i.get("sku_id") for i in current} == set(expected)
                                    and all(
                                        [i.get("good_qty"), i.get("damage_qty")]
                                        == expected[i["sku_id"]]
                                        and i.get("qc_qty") == sum(expected[i["sku_id"]])
                                        for i in current
                                    )
                                ):
                                    with self.cx:
                                        self.cx.execute(
                                            "DELETE FROM ri_qc_receipts WHERE site=? AND step=? AND response IS NULL",
                                            (d["site"], uncertain[0]),
                                        )
                                        self.cx.execute(
                                            "DELETE FROM ri_qc_errors WHERE site=? AND step=?",
                                            (d["site"], uncertain[0]),
                                        )
                                    o.setdefault('qc_date_overrides', {})[sent['sku_id']] = corrected
                                    self.save(history=False)
                                    continue
                        if "/receive/" in uncertain[0]:
                            raw = self.receipt(uncertain[0])[0]
                            sent = json.loads(raw)
                            call(
                                api,
                                "receiving",
                                "select_receiving_asn",
                                body={"inbound_id": o["asn"]},
                            )
                            pending = rows(
                                api,
                                "receiving",
                                "get_to_receive_item_list",
                                {
                                    "inbound_id": o["asn"],
                                    "sku_id": sent["sku_id"],
                                    "qc_item_no": "",
                                },
                            )
                            matches = [
                                item for item in pending if item.get("item_no") == sent["item_no"]
                            ]
                            baseline = o.get("receive_baselines", {}).get(uncertain[0])
                            actual = self.received_quantity(api, sent)
                            if (
                                type(baseline) is int
                                and actual == baseline
                                and len(matches) == 1
                                and matches[0].get("receivable_qty") == sent["qty"]
                            ):
                                # WMS still reports the entire rejected item as awaiting receipt.
                                # The normal receiving checks revalidate quality and quantity before retry.
                                with self.cx:
                                    self.cx.execute(
                                        "DELETE FROM ri_qc_receipts WHERE site=? AND step=? AND response IS NULL",
                                        (d["site"], uncertain[0]),
                                    )
                                    self.cx.execute(
                                        "DELETE FROM ri_qc_errors WHERE site=? AND step=?",
                                        (d["site"], uncertain[0]),
                                    )
                                continue
                        fail(
                            awb
                            + ": WMS trả mã lỗi "
                            + str(rejection[0])
                            + " tại bước "
                            + uncertain[0]
                            + (' · ' + o['qc_date_messages'][uncertain[0]]
                               if o.get('qc_date_messages', {}).get(uncertain[0]) else
                               ' · Lần lỗi cũ không lưu nội dung phản hồi WMS')
                            + "; cần đối chiếu WMS, không tự gửi lại."
                        )
                    fail(
                        awb
                        + ": bước "
                        + uncertain[0]
                        + " chưa rõ kết quả; cần đối chiếu WMS, không gửi lại."
                    )
            for sku, info in o["skus"].items():
                if sum(e["qty"] for e in o["entries"] if e["sku"] == sku) != info["qty"]:
                    fail(awb + " / " + sku + ": cần khai báo đủ Good + Dame trước khi chạy.")
        if o:
            for o in [o]:
                self.repository.reclaim_orphan(d, o)
                reserved = self.cx.execute(
                    "SELECT draft FROM ri_qc_reservations WHERE site=? AND task=?",
                    (d["site"], o["task"]),
                ).fetchone()
                if reserved:
                    if reserved[0] != d["id"]:
                        fail("Task đã thuộc lượt QC khác; không ghi trùng.")
                    continue
                current = rows(api, "riqc", "get_qc_work_list", {"task_id": o["task"]})
                if {r["sku_id"] for r in current} != set(o["skus"]) or any(
                    r.get("qc_qty") != 0 for r in current
                ):
                    fail("QC đã thay đổi trên WMS; chưa chạy lượt này.")
                for sku, info in o["skus"].items():
                    fresh = call(
                        api, "riqc", "get_qc_sku_info", params={"task_id": o["task"], "sku_id": sku}
                    )
                    if (
                        fresh.get("receivable_qty") != info["qty"]
                        or fresh.get("lifecycle") != info["lifecycle"]
                        or fresh.get("is_using_unit") is not False
                        or qc_dates(fresh) != qc_dates(info)
                    ):
                        fail("Thông tin SKU đã thay đổi trên WMS; chưa chạy.")
            with self.cx:
                for o in [o]:
                    old = self.cx.execute(
                        "SELECT draft FROM ri_qc_reservations WHERE site=? AND task=?",
                        (d["site"], o["task"]),
                    ).fetchone()
                    if old and old[0] != d["id"]:
                        fail("Task đã thuộc lượt QC khác; không ghi trùng.")
                    self.cx.execute(
                        "INSERT OR IGNORE INTO ri_qc_reservations VALUES(?,?,?)",
                        (d["site"], o["task"], d["id"]),
                    )
            # Uncertain writes were reconciled above using their original receipt.
            # Only unsent items use the destinations chosen for this Run.
            o["baskets"] = list(baskets)
            self.save()
        self.process_order(api, o, o["baskets"], stage=stage)

    def process_order(self, api, o, baskets, stage=None):
        if stage in (None, "qc"):
            self.process_qc(api, o)
        if stage in (None, "judge"):
            self.process_judging(api, o)
        if stage in (None, "receiving"):
            self.process_receiving(api, o, baskets)

    def process_qc(self, api, o):
        task, asn = o["task"], o["asn"]
        for entry in o["entries"]:
            sku = entry["sku"]
            step = task + "/qc/" + sku + "/" + entry["kind"]
            if not self.receipt(step):
                current = rows(api, "riqc", "get_qc_work_list", {"task_id": task})
                expected = {s: [0, 0] for s in o["skus"]}
                for prior in o["entries"]:
                    receipt = self.receipt(task + "/qc/" + prior["sku"] + "/" + prior["kind"])
                    if receipt:
                        if receipt[1] is None:
                            fail("Bước QC trước chưa rõ kết quả; không gửi tiếp.")
                        expected[prior["sku"]][prior["quality"]] += prior["qty"]
                if {r.get("sku_id") for r in current} != set(expected) or any(
                    [r.get("good_qty"), r.get("damage_qty")] != expected[r["sku_id"]]
                    for r in current
                ):
                    fail("Số lượng QC trên WMS khác lịch sử lượt chạy; không ghi tiếp.")
            # Keep both timestamps and lifecycle supplied by WMS intact.
            payload = dict(
                task_id=task,
                sku_id=sku,
                batch_qty=entry["qty"],
                sku_quality=entry["quality"],
                **o.get('qc_date_overrides', {}).get(sku, qc_date_payload(o['skus'][sku])),
                remark=entry["qc_note"],
                return_qc_images=[],
                return_qc_videos=[],
                return_qc_check_list=[],
                return_reason=o["return_reason"],
                uid="",
            )
            if entry["quality"]:
                payload.update(
                    damage_type=entry["damage_type"], damage_degree=entry["damage_degree"]
                )
            previous = self.receipt(step)
            if previous and previous[1] is not None:
                # Previously accepted dated payloads must remain immutable.
                accepted = json.loads(previous[0])
                for field in ("production_date", "expiration_date", "lifecycle"):
                    payload[field] = accepted.get(field)
            try:
                self.write(api, "riqc", "save_qc_batch", step, payload)
            except WmsRejected as error:
                o.setdefault('qc_date_failures', {})[step] = error.date_error
                o.setdefault('qc_date_messages', {})[step] = error.wms_message
                self.save(history=False)
                if not error.date_error or step in o.get('qc_date_retry_steps', []):
                    raise
                corrected = qc_date_payload(o['skus'][sku], correct=True)
                if all(payload.get(field) == value for field, value in corrected.items()):
                    raise
                current = rows(api, 'riqc', 'get_qc_work_list', {'task_id': task})
                expected = {s: [0, 0] for s in o['skus']}
                for prior in o['entries']:
                    record = self.receipt(task + '/qc/' + prior['sku'] + '/' + prior['kind'])
                    if record and record[1] is not None:
                        sent = json.loads(record[0])
                        expected[sent['sku_id']][sent['sku_quality']] += sent['batch_qty']
                if (len(current) != len(expected) or {r.get('sku_id') for r in current} != set(expected)
                        or any([r.get('good_qty'), r.get('damage_qty')] != expected[r['sku_id']]
                               or r.get('qc_qty') != sum(expected[r['sku_id']]) for r in current)):
                    fail('Số lượng WMS đã thay đổi sau lỗi date; không tự gửi QC lại.')
                o.setdefault('qc_date_retry_steps', []).append(step)
                o.setdefault('qc_date_overrides', {})[sku] = corrected
                # Persist the retry budget before releasing the rejected receipt.
                self.save(history=False)
                with self.cx:
                    self.cx.execute('DELETE FROM ri_qc_receipts WHERE site=? AND step=? AND response IS NULL',
                                    (self.draft['site'], step))
                    self.cx.execute('DELETE FROM ri_qc_errors WHERE site=? AND step=?',
                                    (self.draft['site'], step))
                self.write(api, 'riqc', 'save_qc_batch', step, dict(payload, **corrected))
        if not self.receipt(task + "/complete"):
            actual = rows(api, "riqc", "get_qc_work_list", {"task_id": task})
            expected = {
                sku: [
                    sum(e["qty"] for e in o["entries"] if e["sku"] == sku and e["quality"] == q)
                    for q in (0, 1)
                ]
                for sku in o["skus"]
            }
            if {i.get("sku_id") for i in actual} != set(expected) or any(
                [i.get("good_qty"), i.get("damage_qty")] != expected[i["sku_id"]] for i in actual
            ):
                fail("WMS chưa xác nhận đủ số lượng Good/Dame; chưa hoàn tất QC.")
        complete = self.write(
            api,
            "riqc",
            "complete_qc_task",
            task + "/complete",
            {"task_id": task, "return_reason": o["return_reason"]},
        )
        if complete.get("inbound_id") != asn or complete.get("goto_judge") is not True:
            fail("Kết quả hoàn tất QC chưa khớp ASN/Judging.")

    def process_judging(self, api, o):
        asn = o["asn"]
        if "judge_plan" not in o:
            metadata = call(
                api, "judge", "scan_sheet_id", body={"sheet_id": asn, "pageno": 1, "count": 1000}
            )
            matches = [r for r in metadata.get("list", []) if r.get("inbound_id") == asn]
            if len(matches) != 1:
                fail("Không xác định được dữ liệu Judging của ASN.")
            plan = rows(api, "judge", "get_working_list", {"inbound_id": asn})
            if not plan:
                fail("Judging không có item; cần đối chiếu WMS.")
            expected = {
                (e["sku"], e["quality"], e.get("damage_type", 0)): e["qty"] for e in o["entries"]
            }
            sku_remaining = {
                sku: sum(e["qty"] for e in o["entries"] if e["sku"] == sku) for sku in o["skus"]
            }
            seen_items = set()
            for item in plan:
                itemno = item.get("qc_item_no")
                if (
                    not itemno
                    or itemno in seen_items
                    or item.get("is_judged") != 0
                    or item.get("is_shortage")
                    or item.get("is_abnormal_sku")
                ):
                    fail("Judging có item trùng/đã xử lý/thiếu/bất thường; cần kiểm tra.")
                seen_items.add(itemno)
                mapped = item.get("actual_sku_id_and_qty_list")
                if not isinstance(mapped, list) or not mapped:
                    fail("Thiếu ánh xạ SKU thực tế trong Judging.")
                # WMS judges a combo as one item, possibly Dame even when some
                # physical components are Good. Receiving validates those separately.
                combo = (
                    item.get("sku_mapping_type") == 1
                    or len(mapped) > 1
                    or any(
                        isinstance(m, str) and m.split("(")[0] != item.get("sku_id") for m in mapped
                    )
                )
                entries: list[dict[str, Any]] = []
                for mapping in mapped:
                    match = (
                        re.fullmatch(r"(\d+_\d+)\s*\(\s*(\d+)\s*\)", mapping.strip())
                        if isinstance(mapping, str)
                        else None
                    )
                    if not match:
                        fail("Ánh xạ SKU Judging không hợp lệ.")
                    sku, qty = match.group(1), int(match.group(2))
                    key = (sku, item.get("sku_quality"), item.get("damage_type"))
                    remaining = (
                        sku_remaining.get(sku, 0)
                        if combo
                        else min(expected.get(key, 0), sku_remaining.get(sku, 0))
                    )
                    if qty < 1 or qty > remaining:
                        declared = (
                            "; ".join(
                                f"quality={e['quality']}, damage_type={e.get('damage_type', 0)}, SL={e['qty']}"
                                for e in o["entries"]
                                if e["sku"] == sku
                            )
                            or "không có SKU này"
                        )
                        fail(
                            f"Judging lệch SKU {sku}, item {itemno}: "
                            f"WMS quality={item.get('sku_quality')}, damage_type={item.get('damage_type')}, SL={qty}; "
                            f"khai báo [{declared}]; SL còn đối chiếu={remaining}."
                        )
                    sku_remaining[sku] -= qty
                    if not combo:
                        expected[key] -= qty
                    entries.extend(
                        e
                        for e in o["entries"]
                        if e["sku"] == sku
                        and (combo or (e["sku"], e["quality"], e.get("damage_type", 0)) == key)
                    )
                note_entries = entries
                if combo:
                    note_entries = [
                        e
                        for e in entries
                        if e["quality"] == item.get("sku_quality")
                        and e.get("damage_type", 0) == item.get("damage_type")
                    ]
                    if not note_entries:
                        fail("Chất lượng/lỗi của combo Judging không có trong các SKU đã QC.")
                notes = list(
                    dict.fromkeys(e["judge_note"] for e in note_entries if e["judge_note"])
                )
                if not combo and (
                    len(notes) > 1
                    or any(e.get("damage_degree", 0) != item.get("damage_degree") for e in entries)
                ):
                    fail("Item gộp có ghi chú hoặc mức Dame khác nhau; cần Judging thủ công.")
                item["user_note"] = "; ".join(notes)
            if any(sku_remaining.values()):
                fail("Judging chưa đủ số lượng đã QC.")
            o.update(judge_plan=plan, judge_metadata=matches[0])
            self.save()
        for item in o["judge_plan"]:
            key = asn + "/judge/" + item["qc_item_no"]
            previous = self.receipt(key)
            if previous:
                self.write(api, "judge", "next_item_judge", key, json.loads(previous[0]))
                continue
            self.judge_item(api, asn, o["judge_metadata"], item, key)
        if not self.receipt(asn + "/confirm"):
            state = call(api, "judge", "check_is_all_judged", params={"inbound_id": asn})
            if state.get("is_all_judged") is not True or state.get("is_to_dispute") is not False:
                fail("Chưa hoàn tất Judging hoặc đang dispute; chưa Receiving.")
        self.write(api, "judge", "confirm_judge", asn + "/confirm", {"inbound_id": asn})

    def receiving_guard(self):
        return nullcontext()

    def release_rejected_receive(self, api, o, key, sent):
        if self.reconcile_receive(api, o, key, sent) is not None:
            return 'received'
        rejected = self.cx.execute('SELECT retcode FROM ri_qc_errors WHERE site=? AND step=?',
                                   (self.draft['site'], key)).fetchone()
        if not rejected:
            raise ReceivingPending('Chưa rõ kết quả item; đang chờ xác minh WMS, không gửi trùng.')
        call(api, 'receiving', 'select_receiving_asn', body={'inbound_id': sent['inbound_id']})
        pending = rows(api, 'receiving', 'get_to_receive_item_list',
                       {'inbound_id': sent['inbound_id'], 'sku_id': sent['sku_id'], 'qc_item_no': ''})
        matches = [i for i in pending if i.get('item_no') == sent['item_no']]
        baseline = o.get('receive_baselines', {}).get(key)
        if (type(baseline) is not int or self.received_quantity(api, sent) != baseline
                or len(matches) != 1 or matches[0].get('receivable_qty') != sent['qty']
                or matches[0].get('sku_id', sent['sku_id']) != sent['sku_id']
                or matches[0].get('inbound_id', sent['inbound_id']) != sent['inbound_id']):
            raise ReceivingPending('Số lượng item chưa khớp để thử lại; chờ đối chiếu WMS.')
        with self.cx:
            self.cx.execute('DELETE FROM ri_qc_receipts WHERE site=? AND step=? AND response IS NULL',
                            (self.draft['site'], key))
            self.cx.execute('DELETE FROM ri_qc_errors WHERE site=? AND step=?',
                            (self.draft['site'], key))
        return 'pending'

    def process_receiving(self, api, o, baskets):
        errors = []
        retryable = False
        for sku in o['skus']:
            self.progress('Receiving · ' + sku)
            try:
                self._receive_sku(api, o, baskets, sku)
            except CommandError as error:
                errors.append(sku + ': ' + str(error))
                retryable = retryable or isinstance(error, (ReceivingPending, WmsListChanged, WmsReadInterrupted, WmsRejected))
                o.setdefault('receive_errors', {})[sku] = str(error)
                self.save()
            else:
                o.get('receive_errors', {}).pop(sku, None)
                self.save()
        if errors:
            if retryable:
                raise ReceivingPending('; '.join(errors))
            fail('; '.join(errors))

    def _receive_sku(self, api, o, baskets, sku):
        asn = o['asn']
        # Resolve missing responses even if WMS no longer lists the received item.
        prefix = asn + '/receive/' + sku + '/'
        unresolved = self.cx.execute(
            'SELECT step,payload FROM ri_qc_receipts WHERE site=? AND substr(step,1,?)=? AND response IS NULL',
            (self.draft['site'], len(prefix), prefix)).fetchall()
        unresolved_errors = []
        for step, raw in unresolved:
            try:
                with self.receiving_guard():
                    self.release_rejected_receive(api, o, step, json.loads(raw))
            except CommandError as error:
                unresolved_errors.append(str(error))
        with self.receiving_guard():
            call(api, "receiving", "select_receiving_asn", body={"inbound_id": asn})
            remaining = rows(api, "receiving", "get_to_receive_item_list",
                             {"inbound_id": asn, "sku_id": sku, "qc_item_no": ""})
        budget = {
            (e["quality"], e.get("damage_type", 0)): e["qty"]
            for e in o["entries"]
            if e["sku"] == sku
        }
        prefix = asn + "/receive/" + sku + "/"
        prior_receives = self.cx.execute(
            "SELECT payload FROM ri_qc_receipts WHERE site=? AND substr(step,1,?)=? AND response IS NOT NULL",
            (self.draft["site"], len(prefix), prefix),
        ).fetchall()
        for (raw,) in prior_receives:
            sent = json.loads(raw)
            matched = o.get("receive_items", {}).get(sku, {}).get(sent["item_no"])
            if matched is None:
                matched = next(
                    (i for i in o["judge_plan"] if i["qc_item_no"] == sent["item_no"]), None
                )
            if matched is None:
                fail("Thiếu dữ liệu đối chiếu item đã Receiving.")
            budget[(matched["sku_quality"], matched["damage_type"])] -= sent["qty"]
        seen = set()
        for item in remaining:
            key = (item.get("sku_quality"), item.get("damage_type"))
            qty = integer(item.get("receivable_qty"), "receivable_qty")
            if (
                item.get('sku_id', sku) != sku
                or item.get('inbound_id', asn) != asn
                or
                not isinstance(item.get("item_no"), str)
                or not item["item_no"]
                or item.get("item_no") in seen
                or key not in budget
                or qty > budget[key]
            ):
                fail("Receiving trùng item hoặc vượt số lượng còn lại của lượt.")
            entry = next(
                (
                    e
                    for e in o["entries"]
                    if e["sku"] == sku and (e["quality"], e.get("damage_type", 0)) == key
                ),
                None,
            )
            if not entry or item.get("damage_degree") != entry.get("damage_degree", 0):
                fail("Receiving khác mức hư hỏng khai báo; chưa nhận thêm.")
            seen.add(item.get("item_no"))
            budget[key] -= qty
        if any(budget.values()):
            fail("Danh sách Receiving chưa đủ số lượng của lượt; chưa nhận thêm.")
        errors = list(unresolved_errors)
        retryable = bool(unresolved_errors)
        for item in remaining:
            try:
                with self.receiving_guard():
                    self._receive_item(api, o, baskets, sku, item)
            except CommandError as error:
                errors.append(str(error))
                retryable = retryable or isinstance(error, (WmsRejected, WmsReadInterrupted, WmsListChanged, ReceivingPending))
        if errors:
            if retryable:
                raise ReceivingPending('; '.join(errors))
            fail('; '.join(errors))
        received = {0: 0, 1: 0}
        records = self.cx.execute(
            "SELECT payload,response FROM ri_qc_receipts WHERE site=? AND substr(step,1,?)=?",
            (self.draft["site"], len(prefix), prefix),
        ).fetchall()
        for payload, response in records:
            if response is None:
                fail("Receiving chưa rõ kết quả; cần đối chiếu WMS, không gửi lại.")
            sent = json.loads(payload)
            result = json.loads(response)
            if result.get("is_item_all_received") is not True:
                fail("Receiving chưa xác nhận đủ item.")
            matched = o.get("receive_items", {}).get(sku, {}).get(sent["item_no"])
            if matched is None:
                matched = next(
                    (i for i in o.get("judge_plan", []) if i["qc_item_no"] == sent["item_no"]),
                    None,
                )
            if matched is None or matched.get("sku_quality") not in (0, 1):
                fail("Thiếu chất lượng của item đã nhận; không suy đoán theo rổ mới.")
            received[matched["sku_quality"]] += sent["qty"]
        if any(
            received[q]
            != sum(e["qty"] for e in o["entries"] if e["sku"] == sku and e["quality"] == q)
            for q in (0, 1)
        ):
            fail("Số lượng đã nhận vào rổ chưa khớp khai báo; cần đối chiếu WMS.")


    def _receive_item(self, api, o, baskets, sku, item):
        asn = o["asn"]
        qty = integer(item.get("receivable_qty"), "receivable_qty")
        if not qty:
            return
        quality = item.get("sku_quality")
        entry = next(
            (
                e
                for e in o["entries"]
                if e["sku"] == sku
                and e["quality"] == quality
                and e.get("damage_type", 0) == item.get("damage_type")
            ),
            None,
        )
        if (
            not entry
            or item.get("damage_degree") != entry.get("damage_degree", 0)
            or qty > entry["qty"]
        ):
            fail("Receiving khác chất lượng/số lượng khai báo.")
        itemno = item.get("item_no")
        if not isinstance(itemno, str) or not itemno:
            fail("Receiving thiếu mã item.")
        # Receiving is scoped to this ASN + physical SKU. Its item IDs
        # can differ from the parent combo's Judging ID.
        o.setdefault("receive_items", {}).setdefault(sku, {})[itemno] = dict(item)
        self.save()
        basket = baskets[quality]
        backup_basket = baskets[2] if len(baskets) > 2 else None
        key = asn + "/receive/" + sku + "/" + itemno
        previous = self.receipt(key)
        if previous:
            if previous[1] is not None:
                return
            raise ReceivingPending('Item đang đối chiếu lần gửi trước; chưa gửi lại.')
        if o.get('receive_use_backup', {}).get(key):
            if not backup_basket:
                raise ReceivingPending('Different key batch: cần nhập box phụ để tiếp tục item.')
            basket = backup_basket

        def _receive_into(target_basket):
            cache = getattr(self, "_scanned_baskets", None)
            if cache is None:
                cache = {}
                self._scanned_baskets = cache
            if cache.get(id(api)) != target_basket:
                scan = call(api, "receiving", "scan_device_id", body={"device_id": target_basket})
                if scan.get("device_id", target_basket).upper() != target_basket:
                    fail("WMS trả về rổ khác rổ đã chọn.")
                cache[id(api)] = target_basket
            call(api, "receiving", "select_receiving_asn", body={"inbound_id": asn})
            body = dict(
                device_id=target_basket,
                inbound_id=asn,
                item_no=itemno,
                sku_id=sku,
                qty=qty,
                uid_list=[],
            )
            o.setdefault("receive_baselines", {})[key] = self.received_quantity(api, body)
            self.save()
            try:
                return body, self.write(api, "receiving", "save_received_item", key, body)
            except WmsRejected:
                cache.pop(id(api), None)
                raise

        try:
            _, saved = _receive_into(basket)
        except WmsRejected as error:
            text = re.sub(r'[_\s]+', ' ', error.wms_message.lower())
            different_batch = 'key' in text and 'batch' in text and ('different' in text or 'difference' in text)
            if different_batch:
                o.setdefault('receive_use_backup', {})[key] = True
                self.save()
            if not backup_basket or backup_basket == basket:
                raise
            if not different_batch and error.retcode != -260019:
                raise
            raw_sent = self.receipt(key)
            sent = json.loads(raw_sent[0]) if raw_sent else {}
            baseline = o.get("receive_baselines", {}).get(key)
            call(api, "receiving", "select_receiving_asn", body={"inbound_id": asn})
            pending_items = rows(
                api,
                "receiving",
                "get_to_receive_item_list",
                {"inbound_id": asn, "sku_id": sku, "qc_item_no": ""},
            )
            matched_items = [it for it in pending_items if it.get("item_no") == itemno]
            actual = self.received_quantity(api, sent) if sent else None
            if not (
                type(baseline) is int
                and actual == baseline
                and len(matched_items) == 1
                and matched_items[0].get("receivable_qty") == qty
            ):
                raise
            with self.cx:
                self.cx.execute(
                    "DELETE FROM ri_qc_receipts WHERE site=? AND step=? AND response IS NULL",
                    (self.draft["site"], key),
                )
                self.cx.execute(
                    "DELETE FROM ri_qc_errors WHERE site=? AND step=?",
                    (self.draft["site"], key),
                )
            _, saved = _receive_into(backup_basket)
        if saved.get("is_item_all_received") is not True:
            fail("WMS chưa xác nhận nhận đủ item; cần kiểm tra.")

    def judge_item(self, api, asn, meta, item, key):
        details = call(
            api,
            "judge",
            "search_sku_checked_list",
            params={"inbound_id": asn, "sku_id": item["sku_id"], "qc_item_no": item["qc_item_no"]},
        )
        matches = [r for r in details.get("list", []) if r.get("qc_item_no") == item["qc_item_no"]]
        if len(matches) != 1:
            fail("Không xác định được chi tiết item Judging.")
        detail = matches[0]
        if detail.get("is_disputed") or detail.get("is_skip_judge_result") is not True:
            fail("Item cần quyết định Judging bổ sung trên WMS.")
        body = {"inbound_id": asn, "qc_item_no": item["qc_item_no"]}
        for field in ("seller_region", "is_sbs", "is_cb", "total_price", "return_status"):
            if field not in meta:
                fail("Thiếu dữ liệu Judging: " + field)
            body[field] = meta[field]
        for field in (
            "damage_type",
            "judge_result",
            "sku_quality",
            "is_shortage",
            "is_shop_disable_rts",
            "item_price",
            "is_abnormal_sku",
            "return_reason",
            "channel_integrated_type",
            "parcel_threshold_value",
        ):
            if field not in detail:
                fail("Thiếu dữ liệu Judging: " + field)
            body[field] = detail[field]
        for field in ("sku_id", "sku_quality", "damage_type", "damage_degree"):
            if detail.get(field) != item.get(field):
                fail("Chi tiết Judging đã thay đổi.")
        suggestion = call(api, "judge", "get_suggest_follow_up", body=body)
        suggested = suggestion.get("suggest_follow_up")
        if (
            suggested not in (4, 8)
            or (suggested != 4 and suggestion.get("disable_modify_follow_up") is not False)
            or 4 in suggestion.get("disable_follow_up_action_list", [])
        ):
            fail("WMS không cho chuyển item sang Receive.")
        # Mirror the observed website defaults, not the raw pre-form value (3PL
        # detail may contain 0 before the website initializes its claim control).
        expected_claim = 3 if item.get("damage_type") == 6 else 0
        if detail.get("need_3pl_claim") not in (None, 0, expected_claim):
            fail("Claim khác mặc định đã xác minh; cần xử lý trên WMS.")
        self.write(
            api,
            "judge",
            "next_item_judge",
            key,
            dict(
                pageno=1,
                count=1000,
                inbound_id=asn,
                sku_id=item["sku_id"],
                qc_item_no=item["qc_item_no"],
                is_skip_judge_result=detail["is_skip_judge_result"],
                claim_images=detail.get("claim_image_url_list") or [],
                dispute_reason_code=detail.get("dispute_reason_code"),
                need_3pl_claim=expected_claim,
                suggest_follow_up=suggested,
                follow_up=4,
                follow_up_remark=item["user_note"],
            ),
        )


def save_scan_state(db, owner, payload, actor="desktop"):
    """Persist browser confirmations locally without a WMS request."""
    if not actor:
        fail("Không xác định được người kiểm hàng.")
    with _LOCK, closing(sqlite3.connect(db, timeout=10)) as cx:
        initialize(cx)
        repository = qc_repository.QcRepository(cx, owner, actor)
        if (owner, actor) not in _RUNS:
            repository.recover_interrupted_run()
        batch = _BATCHES.get((owner, actor), {})
        draft = repository.save_scan_state(payload, running_orders=batch.get("orders", ()))
        return {"ok": True, "data": {"qc_draft": draft}}


def execute_run(db, owner, actor, request):
    if not _LOCK.acquire(blocking=False):
        fail("Đang tra hoặc sửa đơn; thử Run lại sau khi hoàn tất.")
    locked = True
    key = (owner, actor)
    try:
        if not actor:
            fail("Không xác định được người gửi lệnh QC.")
        if _RUNS:
            fail("Một lượt QC đang chạy; đơn mới sẽ chờ lượt sau.")
        with closing(sqlite3.connect(db, timeout=10)) as cx:
            initialize(cx)
            raw = qc_repository.QcRepository(cx, owner, actor).recover_interrupted_run()
            if raw is None:
                fail("Gửi qc xem VNDL/VNDB <mã vận đơn> trước.")
            draft = json.loads(raw)
            if request.args.get("order_ids"):
                selected = request.args["order_ids"].upper().split(",")
                if len(selected) != len(set(selected)) or len(selected) > 20 or any(
                    awb not in draft["orders"] or draft["orders"][awb].get("done") for awb in selected
                ):
                    fail("Danh sách đơn chạy đã thay đổi; tải lại trước khi chạy.")
                draft["orders"] = {awb: draft["orders"][awb] for awb in selected}
            # Browser drafts opt into persisted physical inspection. Existing
            # SeaTalk/CLI declarations retain their explicit-command workflow.
            if "scan_state" in draft:
                qc_repository.validate_confirmations(draft)
            flow = Flow(cx, owner, actor, draft, raw)
            flow.run_order_ids = set(draft["orders"])
            draft["running_orders"] = [
                awb for awb, o in draft["orders"].items() if not o.get("done")
            ]
            with wms_sessions.warehouse_scope(draft["site"]):
                api = wms_sessions.desktop_opener(draft["site"])
                if not callable(getattr(api, "ri_qc_request", None)):
                    fail("Chưa có kết nối WMS trực tiếp hỗ trợ QC.")
                preview_factory = getattr(api, "qc_preview_session", None)
                with (
                    preview_factory() if callable(preview_factory) else nullcontext(None)
                ) as preview:
                    _RUNS[key] = threading.Event()
                    _BATCHES[key] = {
                        "orders": set(draft["orders"]),
                        "preview": preview,
                        "site": draft["site"],
                    }
                    _LOCK.release()
                    locked = False
                    try:
                        baskets = [
                            request.args["good_basket"].upper(),
                            request.args["dame_basket"].upper(),
                        ]
                        if request.args.get("backup_basket"):
                            baskets.append(request.args["backup_basket"].upper())
                        message = flow.run_selected(
                            api,
                            baskets,
                            int(request.args.get("workers") or 1),
                        )
                    finally:
                        # Finish any current scan before disposing its read connection.
                        _LOCK.acquire()
                        locked = True
                        _BATCHES.pop(key, None)
                        _RUNS.pop(key, None)
                        draft.pop("running_orders", None)
                        if draft["state"] == "running":
                            draft["state"] = "paused"
                        flow.save()
            latest = json.loads(
                cx.execute(
                    "SELECT data FROM ri_qc_drafts WHERE owner=? AND actor=?", key
                ).fetchone()[0]
            )
            return {
                "ok": True,
                "command": request.command_id,
                "message": message,
                "data": {"qc_draft": latest},
            }
    finally:
        if locked:
            _LOCK.release()


def execute(db, owner, request):
    action = request.command_id.rsplit(".", 1)[-1]
    actor = request_actor.get()
    if action == "run":
        return execute_run(db, owner, actor, request)
    if action in ("status", "stop"):
        if not actor:
            fail("Không xác định được người gửi lệnh QC.")
        event = _RUNS.get((owner, actor))
        if action == "stop" and event is not None:
            event.set()
        with closing(sqlite3.connect(db, timeout=10)) as cx:
            initialize(cx)
            repository = qc_repository.QcRepository(cx, owner, actor)
            if event is None:
                # Recheck ownership under the same lock used to start a run;
                # otherwise status could clear a run that started while reading.
                with _LOCK:
                    event = _RUNS.get((owner, actor))
                    raw = (
                        repository.read_raw()
                        if event is not None
                        else repository.recover_interrupted_run()
                    )
            else:
                raw = repository.read_raw()
        draft = json.loads(raw) if raw else None
        return {
            "ok": True,
            "message": (
                (
                    "Đã yêu cầu dừng sau yêu cầu WMS đang thực hiện."
                    if event is not None
                    else "Không có lượt đang chạy."
                )
                if action == "stop"
                else ""
            ),
            "data": {"qc_draft": draft},
        }
    if not _LOCK.acquire(blocking=False):
        fail("Một lượt QC đang xử lý; chờ hoàn tất rồi gửi lại.")
    try:
        with closing(sqlite3.connect(db, timeout=10)) as cx:
            initialize(cx)
            actor = request_actor.get()
            if not actor:
                fail("Không xác định được người gửi lệnh QC.")
            repository = qc_repository.QcRepository(cx, owner, actor)
            raw = (
                repository.read_raw()
                if (owner, actor) in _RUNS
                else repository.recover_interrupted_run()
            )
            draft = json.loads(raw) if raw else None
            action = request.command_id.rsplit(".", 1)[-1]
            if action == "preview" and draft is None:
                draft = dict(id=uuid.uuid4().hex, site=request.site, state="draft", orders={})
            if draft is None:
                fail("Gửi qc xem VNDL/VNDB <mã vận đơn> trước.")
            flow = Flow(cx, owner, actor, draft, raw)
            resolution = None
            batch = _BATCHES.get((owner, actor))
            if _RUNS and batch is None and action in ("preview", "resolve"):
                fail("Một người dùng khác đang chạy QC; chờ lượt đó hoàn tất để tra đơn.")
            if batch:
                if action == "clear" or (request.site and request.site != batch["site"]):
                    fail("Lượt đang chạy; chỉ thêm hoặc sửa đơn chờ trong cùng kho.")
                targets = (
                    set(re.split(r"[, ]+", request.args["awbs"].upper()))
                    if action == "preview"
                    else {request.args.get("awb", "").upper()}
                )
                if targets & batch["orders"]:
                    fail("Đơn đang thuộc lượt chạy; chỉ sửa các đơn chờ lượt sau.")
            if action == "clear":
                flow.repository.clear(flow.saved_data)
                message = "Đã xóa lượt khai báo QC. Lịch sử các bước WMS vẫn được giữ."
            elif action == "status":
                message = flow.show()
            elif action in ("remove_order", "remove_entry"):
                awb = request.args["awb"].upper()
                if awb not in draft["orders"]:
                    fail("Vận đơn không có trong lượt.")
                if action == "remove_order":
                    del draft["orders"][awb]
                else:
                    order = draft["orders"][awb]
                    if flow.has_writes(order):
                        order.setdefault("submitted_entries", order["entries"])
                        order["local_edit"] = True
                    order["entries"] = [
                        e
                        for e in order["entries"]
                        if (e["sku"], e["kind"]) != (request.args["sku"], request.args["kind"])
                    ]
                if not draft["orders"]:
                    draft["state"] = "draft"
                    draft.pop("baskets", None)
                flow.save()
                message = flow.show()
            elif action == "replace":
                message = flow.replace_sku(request.args)
            elif action in ("good", "damage"):
                message = flow.declare(request.args, action == "damage")
            else:
                if request.site and request.site != draft["site"]:
                    if action == "preview" and not draft["orders"]:
                        draft.update(site=request.site, state="draft")
                        draft.pop("baskets", None)
                    else:
                        fail("Lượt hiện tại thuộc kho khác. Hoàn tất hoặc qc xóa trước.")
                if batch and batch["preview"] is None:
                    fail("Kết nối hiện tại chưa hỗ trợ tra đơn trong lúc chạy QC.")
                with nullcontext() if batch else wms_sessions.warehouse_scope(draft["site"]):
                    api = batch["preview"] if batch else wms_sessions.desktop_opener(draft["site"])
                    if not callable(getattr(api, "ri_qc_request", None)):
                        fail("Chưa có kết nối WMS trực tiếp hỗ trợ QC.")
                    if action == "preview":
                        message = flow.preview(
                            api,
                            list(dict.fromkeys(re.split(r"[, ]+", request.args["awbs"].upper()))),
                            default_good=bool(request.args.get("default_good")),
                        )
                    elif action == "resolve":
                        resolution = flow.resolve_barcode(
                            api, request.args["awb"].upper(), request.args["code"].upper()
                        )
                        message = "Đã đối chiếu mã với đơn đang chọn."
                    else:
                        fail("Lệnh QC chưa hỗ trợ.")
            return {
                "ok": True,
                "command": request.command_id,
                "message": message,
                "data": {
                    "qc_draft": None if action == "clear" else draft,
                    **({"qc_resolution": resolution} if resolution is not None else {}),
                },
            }
    finally:
        _LOCK.release()
