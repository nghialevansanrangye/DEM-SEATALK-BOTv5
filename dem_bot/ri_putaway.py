"""Direct RI putaway, restricted to the last confirmed Sheet import per warehouse."""

from contextlib import closing
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Any
from urllib.parse import quote

from . import ri_report, ri_sheet, wms_sessions
from .ri_sheet_records import sheet_index
from .ri_sheet_sync import MARKER, read_notes
from . import ri_putaway_store


class PutawayError(ValueError):
    pass


def quantity(value):
    try:
        if isinstance(value, bool):
            raise ValueError()
        number = Decimal(str(value))
        if (
            not number.is_finite()
            or number != number.to_integral_value()
            or not 0 <= number <= 1000000
        ):
            raise ValueError()
        return int(number)
    except (InvalidOperation, ValueError):
        raise PutawayError("Số lượng không hợp lệ; chưa submit.") from None


def latest_batch(data_dir, device, site=None):
    candidates = []
    legacy = []
    for warehouse in ((site,) if site else ("VNDB", "VNDL")):
        files = list((Path(data_dir) / "ri-reports").glob(f"written-{warehouse}-*.json"))
        if not files:
            continue
        # Never fall back to an older import when the latest import is incomplete.
        latest = max(files, key=lambda path: path.stat().st_mtime_ns)
        saved = json.loads(latest.read_text(encoding="utf-8"))
        if saved.get("state") != "done":
            raise PutawayError(f"{warehouse}: lượt ghi Sheet chưa xác nhận; chưa rack.")
        if "putaway_rows" not in saved:
            legacy.append(warehouse)
            continue
        rows = [row for row in saved.get("putaway_rows", []) if row.get("box") == device]
        if rows:
            age = time.time() - saved.get("written_at", 0)
            if not 0 <= age <= 86400:
                raise PutawayError("Lượt cập nhật Sheet quá 24 giờ; cập nhật lại trước khi rack.")
            candidates.append((warehouse, rows))
    if legacy and (site or not candidates):
        warehouses = ", ".join(legacy)
        instruction = f"cập nhật sheet {site}" if site else "cập nhật sheet"
        raise PutawayError(
            f"{warehouses}: lượt Sheet cũ chưa lưu mã rổ cho chức năng rack. "
            f'Chạy `{instruction}` rồi gửi lại `rack {site + " " if site else ""}{device}`. '
            "Chưa submit SKU nào."
        )
    if not candidates:
        raise PutawayError(
            f"Không có rổ {device} trong lượt cập nhật Sheet mới nhất"
            + (f" của {site}" if site else "")
            + ". Kiểm tra đã đóng rổ, cập nhật Sheet chứa rổ ở loc RS/trống rồi rack lại. Chưa submit SKU nào."
        )
    if len(candidates) > 1 or (legacy and not site):
        raise PutawayError(
            "Chưa xác định duy nhất kho của rổ. Dùng rack VNDB <rổ> hoặc rack VNDL <rổ>."
        )
    return candidates[0]


def sheet_plan(data_dir, site, snapshot, *, read_cache=None, all_records=None, resolved=None):
    """Verify live Sheet rows still match the import before changing WMS stock."""
    workbook_id = ri_sheet.configured_sheet_id(data_dir)
    if any(
        row.get("workbook_id") != workbook_id
        or not row.get("fingerprint")
        or not row.get("source_key")
        for row in snapshot
    ):
        raise PutawayError(
            "Lượt Sheet cũ hoặc khác workbook; cập nhật Sheet lại để xác minh đúng bản ghi trước khi rack."
        )
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + workbook_id
    plan: dict[str, dict[str, Any]] = {}
    read_cache = {} if read_cache is None else read_cache
    with ri_sheet.open_session(data_dir) as session:
        for title in sorted({row["title"] for row in snapshot}):
            records = [row for row in snapshot if row["title"] == title]
            prefix = "'" + title.replace("'", "''") + "'!"
            cache_key = (workbook_id, title)
            if cache_key not in read_cache:
                grid = ri_sheet._get(
                    session,
                    base + "/values/" + quote(prefix + "A1:AV50002", safe=""),
                    valueRenderOption="UNFORMATTED_VALUE",
                ).get("values", [])
                if not isinstance(grid, list) or len(grid) > 50001:
                    raise PutawayError("Phạm vi Sheet quá lớn hoặc không hợp lệ; chưa rack.")
                read_cache[cache_key] = grid
            grid = read_cache[cache_key]
            headers = grid[:1]
            if not headers or any(
                headers[0].count(h) != 1 for h in ("Sku", "WMS Qty", "Location_id")
            ):
                raise PutawayError("Sheet thiếu hoặc trùng cột SKU, WMS Qty, Location_id.")
            identities = sheet_index(headers[0], grid)
            notes_key = (workbook_id, title, "notes")
            if notes_key not in read_cache:
                if headers[0].count("LM Tracking Number") == 1:
                    read_cache[notes_key] = read_notes(
                        ri_sheet._get, session, base, title,
                        headers[0].index("LM Tracking Number"), len(grid),
                    )
                else:
                    read_cache[notes_key] = {}
            markers = {}
            for number, note in read_cache[notes_key].items():
                found = MARKER.findall(note)
                for key, signature in found:
                    markers.setdefault(key, []).append((number, signature, len(found)))
            indexes = [headers[0].index(h) for h in ("Sku", "WMS Qty", "Location_id")]
            for record in records:
                marked = markers.get(record["source_key"], [])
                if marked:
                    if (len(marked) != 1 or marked[0][2] != 1
                            or marked[0][1] != record["fingerprint"]
                            or not 2 <= marked[0][0] <= len(grid)):
                        raise PutawayError("Định danh dòng Sheet bị trùng hoặc thay đổi; chưa rack SKU này.")
                    matches = [marked[0][0]]
                else:
                    matches = identities.get(record["fingerprint"], [])
                if len(matches) != 1:
                    raise PutawayError(
                        "Không xác định được duy nhất bản ghi RI trên Sheet; cập nhật lại trước khi rack."
                    )
                row = grid[matches[0] - 1]
                if len(row) <= max(indexes):
                    raise PutawayError(
                        "Dòng Sheet đã thay đổi hoặc thiếu dữ liệu; cập nhật lại Sheet."
                    )
                sku, qty, location = (row[i] for i in indexes)
                sku, location, qty = str(sku).strip(), str(location).strip(), quantity(qty)
                if sku != record["sku"] or qty != quantity(record["qty"]):
                    raise PutawayError(
                        "Dữ liệu Sheet khác lượt vừa cập nhật; chưa rack để tránh nhầm rổ."
                    )
                if not location:
                    details = f"{sku} (dòng {matches[0]}, SL {qty})"
                    raise PutawayError(
                        "Chưa có Location_id đích cho SKU: "
                        + details
                        + ". Cần xác định vị trí đích rồi cập nhật lại Sheet trước khi rack. Chưa submit SKU nào."
                    )
                if not re.fullmatch(r"[0-9]+_[0-9]+", sku) or qty <= 0:
                    raise PutawayError(
                        f'Dòng {record["row"]}: SKU {sku} hoặc số lượng {qty} không hợp lệ; chưa submit.'
                    )
                if not re.fullmatch(re.escape(site) + r"(?:-[A-Z0-9_]+){5,}", location):
                    raise PutawayError(
                        f'SKU {sku}, dòng {record["row"]}: Location_id {location} không hợp lệ cho kho {site}; chưa submit.'
                    )
                entry = plan.setdefault(sku, {"location": location, "qty": 0})
                if location != entry["location"] or "allocations" in entry:
                    allocations = entry.setdefault("allocations", {entry["location"]: entry["qty"]})
                    allocations[location] = allocations.get(location, 0) + qty
                entry["qty"] += qty
                quantity(entry["qty"])
                if resolved is not None:
                    resolved[record["source_key"]] = (location, qty)
    return plan


def working(transport, site, device):
    items = {}
    # WMS can reorder rows between requests; validate one complete snapshot.
    result = transport.ri_putaway("list", device, page=1)
    if (
        not isinstance(result, dict)
        or type(result.get("retcode")) is not int
        or result["retcode"] != 0
    ):
        raise PutawayError("WMS không xác nhận danh sách rổ; chưa submit.")
    data = result.get("data") or {}
    extra = data.get("extra") or {}
    current = extra.get("task_id", "")
    if not current and data.get("total") == 0 and data.get("list") == []:
        raise PutawayError(
            f"{site} {device}: WMS chưa trả task Standard Putaway cho rổ này. "
            "Kiểm tra rổ đã đóng và nhập rổ trong Standard Putaway đúng kho, "
            "sau đó gửi lại lệnh rack. Chưa submit."
        )
    if not isinstance(current, str) or not re.fullmatch("PA" + site + r"[0-9]+", current):
        raise PutawayError(f"Task WMS thiếu mã hoặc không thuộc kho {site}; chưa submit.")
    if str(extra.get("device_id", "")).upper() != device:
        raise PutawayError(f"Task WMS không khớp rổ {device}; chưa submit.")
    if extra.get("is_onhold") != 0:
        raise PutawayError("Task đang on hold hoặc thiếu thông tin on hold; chưa submit.")
    count, rows = data.get("total"), data.get("list")
    if (
        type(count) is not int
        or not 0 <= count <= 2000
        or not isinstance(rows, list)
        or len(rows) > 2000
    ):
        raise PutawayError("Task thay đổi khi đọc danh sách; chưa submit.")
    for row in rows:
        sku = row.get("sku_id") if isinstance(row, dict) else None
        if not isinstance(sku, str) or not sku or sku in items:
            raise PutawayError("Danh sách rổ thiếu hoặc trùng SKU; chưa submit.")
        items[sku] = row
    if len(items) == count:
        return current, items
    raise PutawayError("Chưa đọc đủ danh sách rổ; chưa submit.")


def run(data_dir, device, site=None):
    device = device.upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_-]{1,39}", device):
        raise PutawayError("Mã rổ không hợp lệ.")
    # Share the import lock so the source cannot change midway through this command.
    held = ri_report.acquire_sites(site)
    if held is None:
        raise PutawayError("Đang cập nhật Sheet hoặc rack rổ khác; chờ hoàn tất.")
    try:
        site, snapshot = latest_batch(data_dir, device, site)
        with wms_sessions.warehouse_scope(site):
            transport = wms_sessions.desktop_opener(site)
            if transport is None or not callable(getattr(transport, "ri_putaway", None)):
                raise PutawayError("Chưa có kết nối WMS trực tiếp cho kho này.")
            task, items = working(transport, site, device)
            with closing(sqlite3.connect(Path(data_dir) / "ri-putaway.sqlite3")) as cx:
                cx.execute(
                    "CREATE TABLE IF NOT EXISTS submits "
                    "(site TEXT, task TEXT, sku TEXT, location TEXT, qty INTEGER, state TEXT, "
                    "PRIMARY KEY(site,task,sku))"
                )
                cx.execute(
                    "CREATE TABLE IF NOT EXISTS submit_locations "
                    "(site TEXT, task TEXT, sku TEXT, location TEXT, qty INTEGER, state TEXT, "
                    "PRIMARY KEY(site,task,sku,location))"
                )
                cx.execute("INSERT OR IGNORE INTO submit_locations SELECT * FROM submits")
                ri_putaway_store.initialize(cx)
                cx.commit()
                workbook = ri_sheet.configured_sheet_id(data_dir)
                plan, skipped, source_records, source_allocations = {}, {}, {}, {}
                read_cache: dict[tuple[str, str], Any] = {}
                for sku in items:
                    records = [row for row in snapshot if row.get("sku") == sku]
                    if not records:
                        skipped[sku] = "không có trong lượt Sheet của rổ này."
                        continue
                    try:
                        records, _excluded = ri_putaway_store.available_records(
                            cx, workbook, site, task, records
                        )
                        if not records:
                            skipped[sku] = (
                                "bản ghi RI đã thuộc task rack cũ; cập nhật Sheet chứa lượt mới của rổ."
                            )
                            continue
                        resolved: dict[str, tuple[str, int]] = {}
                        plan.update(
                            sheet_plan(
                                data_dir,
                                site,
                                records,
                                read_cache=read_cache,
                                all_records=snapshot,
                                resolved=resolved,
                            )
                        )
                        source_records[sku] = records
                        source_allocations[sku] = resolved
                    except (PutawayError, ri_putaway_store.SourceAssignmentError) as error:
                        skipped[sku] = str(error).replace(
                            "Chưa submit SKU nào.", "Chưa submit SKU này."
                        )
                messages, failed = [], False
                for sku in sorted(items):
                    if sku not in plan:
                        messages.append(
                            f'{sku}: bỏ qua — {skipped.get(sku, "chưa có dữ liệu Sheet hợp lệ.")}'
                        )
                        failed = True
                        continue
                    entry, item = plan[sku], items[sku]
                    allocations = entry.get("allocations", {entry["location"]: entry["qty"]})
                    prior = cx.execute(
                        "SELECT location,qty,state FROM submit_locations WHERE site=? AND task=? AND sku=?",
                        (site, task, sku),
                    ).fetchall()
                    try:
                        allocations = ri_putaway_store.reconcile_allocations(
                            cx,
                            workbook,
                            site,
                            task,
                            sku,
                            source_records[sku],
                            allocations,
                            source_allocations[sku],
                            prior,
                        )
                    except ri_putaway_store.SourceAssignmentError as error:
                        messages.append(f"{sku}: {error}")
                        failed = True
                        continue
                    completed = {loc for loc, qty, state in prior}
                    remaining = [
                        (loc, qty)
                        for loc, qty in sorted(allocations.items())
                        if loc not in completed
                    ]
                    if not remaining:
                        messages.append(
                            f"{sku}: đã gửi đủ các location trước đó; không submit lại."
                        )
                        continue
                    received, putaway = quantity(item.get("received_qty")), quantity(
                        item.get("putaway_qty")
                    )
                    if item.get("is_using_unit") is not False or received - putaway != sum(
                        q for _, q in remaining
                    ):
                        messages.append(
                            f"{sku}: bỏ qua — số lượng chờ WMS không khớp Sheet hoặc dùng đơn vị đặc biệt."
                        )
                        failed = True
                        continue
                    stop = False
                    expected_remaining = received - putaway
                    for location, qty in remaining:
                        # Check the remaining quantity again after every successful split.
                        try:
                            current_task, current_items = working(transport, site, device)
                            current = current_items.get(sku, {})
                            valid = (
                                current_task == task
                                and current.get("is_using_unit") is False
                                and quantity(current.get("received_qty"))
                                - quantity(current.get("putaway_qty"))
                                == expected_remaining
                            )
                        except Exception:
                            valid = False
                        if not valid:
                            messages.append(
                                f"{sku}: dừng — dữ liệu rổ thay đổi hoặc chưa cập nhật số lượng; chưa submit phần tiếp theo."
                            )
                            failed = stop = True
                            break
                        try:
                            with cx:
                                ri_putaway_store.claim_records(
                                    cx,
                                    workbook,
                                    site,
                                    task,
                                    source_records[sku],
                                    resolved=source_allocations[sku],
                                )
                                cx.execute(
                                    "INSERT INTO submit_locations VALUES(?,?,?,?,?,?)",
                                    (site, task, sku, location, qty, "uncertain"),
                                )
                        except ri_putaway_store.SourceAssignmentError as error:
                            raise PutawayError(str(error)) from None
                        try:
                            result = transport.ri_putaway(
                                "submit", device, sku=sku, location=location, qty=qty
                            )
                            accepted = (
                                isinstance(result, dict)
                                and type(result.get("retcode")) is int
                                and result["retcode"] == 0
                                and isinstance(result.get("data"), dict)
                                and result["data"].get("sku_id") == sku
                            )
                        except Exception:
                            accepted = False
                        if not accepted:
                            messages.append(
                                f"{sku}: chưa xác nhận submit {qty} → {location}; dừng, không tự gửi lại. Kiểm tra WMS."
                            )
                            failed = stop = True
                            break
                        with cx:
                            cx.execute(
                                "UPDATE submit_locations SET state='accepted' WHERE site=? AND task=? AND sku=? AND location=?",
                                (site, task, sku, location),
                            )
                        expected_remaining -= qty
                        messages.append(f"{sku}: WMS xác nhận {qty} → {location}.")
                    if stop:
                        break
                return {
                    "ok": not failed,
                    "command": "ri.rack",
                    "message": f"Rack {device} · {site} · {task}\n" + "\n".join(messages),
                }
    finally:
        ri_report.release_sites(held)
