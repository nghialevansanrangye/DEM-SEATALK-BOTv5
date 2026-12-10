"""Independent Onhand export pipeline for check gap; no RI state or operations."""

import io
import math
from pathlib import Path
import re
import time
import uuid
from typing import Any
import zipfile
from urllib.parse import urlsplit

from .spreadsheet_io import read_xlsx, xlsx_sheet_names
from .report_jobs import ExportJournal, CandidateTracker, AmbiguousExport
from .errors import RemoteOperationError


class OnhandError(RemoteOperationError):
    pass


def download_url(value, site):
    try:
        if not isinstance(value, str) or not 0 < len(value) <= 8192 or site not in ("VNDL", "VNDB"):
            raise ValueError()
        url = urlsplit(value)
        if (
            url.scheme != "https"
            or url.hostname != "wms.ssc.shopee.vn"
            or url.port not in (None, 443)
            or url.username
            or url.password
            or url.fragment
            or any(ord(c) <= 32 or ord(c) == 127 for c in value)
            or not re.fullmatch(
                r"/oss_downloads/shopee-wms-s3-live/inventory_map/onhand/"
                r"[0-9]{8}/RC[0-9]{1,40}_" + site + r"_ON-HAND_INVENTORY_MAP\.xlsx",
                url.path,
            )
        ):
            raise ValueError()
    except ValueError:
        raise OnhandError("Đường dẫn tải Onhand không hợp lệ hoặc sai kho.") from None
    return value


def tasks(transport, start, end):
    rows, total = {}, None
    for page in range(1, 101):
        result = transport.onhand_report("list", start=start, end=end, page=page)
        if (
            isinstance(result, dict)
            and type(result.get("retcode")) is int
            and result["retcode"] != 0
        ):
            raise OnhandError(
                "Report Center chưa xác nhận danh sách Onhand.", retcode=result["retcode"]
            )
        if (
            not isinstance(result, dict)
            or type(result.get("retcode")) is not int
            or result["retcode"] != 0
        ):
            raise OnhandError("Report Center chưa xác nhận danh sách Onhand.")
        data = result.get("data")
        if not isinstance(data, dict):
            raise OnhandError("Report Center trả dữ liệu không hợp lệ.")
        count, batch = data.get("total"), data.get("list")
        if (
            type(count) is not int
            or not 0 <= count <= 10000
            or not isinstance(batch, list)
            or len(batch) > 100
            or total is not None
            and total != count
        ):
            raise OnhandError("Danh sách Report Center chưa đầy đủ hoặc thay đổi.")
        total = count
        for row in batch:
            key = row.get("task_id") if isinstance(row, dict) else None
            if not isinstance(key, str) or not re.fullmatch(r"RC[0-9]{1,40}", key) or key in rows:
                raise OnhandError("Report Center trả mã tác vụ thiếu hoặc trùng.")
            rows[key] = row
        if len(rows) == total:
            return rows
        if not batch or len(rows) > total:
            break
    raise OnhandError("Chưa đọc đủ Report Center; chưa chọn file Onhand.")


def inventory(content, site, month, zones, max_rows):
    from .reconcile_bot import header, location

    rows: list[dict[str, Any]] = []
    scanned = 0
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            sheets = xlsx_sheet_names(archive)
        for title, _ in sheets:
            columns = None

            def consume(row, _date):
                nonlocal columns, scanned
                if columns is None:
                    names = list(map(header, row))
                    required = (
                        {"WHS", "WH", "WAREHOUSE"},
                        {"SKUID", "SKU"},
                        {"LOCATION", "LOCATIONID"},
                        {"ONHANDQTY", "ONHANDQUANTITY"},
                    )
                    if not all(set(names) & group for group in required):
                        raise OnhandError(
                            "File Onhand thiếu cột kho, SKU, Location hoặc On-hand Qty."
                        )
                    columns = [
                        next(i for i, name in enumerate(names) if name in group)
                        for group in required
                    ]
                    return
                scanned += 1
                if scanned > 1000000:
                    raise OnhandError("File Onhand vượt giới hạn một triệu dòng.")
                wh, sku, loc, qty = [str(row[i]).strip() if i < len(row) else "" for i in columns]
                if wh.upper() != site:
                    raise OnhandError("File Onhand có dữ liệu sai kho; chưa đối chiếu.")
                parts = loc.upper().split("-")
                if len(parts) < 2 or parts[0] != site:
                    raise OnhandError("File Onhand có Location không thuộc kho.")
                if parts[1] not in zones:
                    return
                try:
                    loc, _, _, loc_month = location(loc)
                except ValueError:
                    raise OnhandError("Location Onhand thiếu tháng hợp lệ.") from None
                if loc_month != month:
                    return
                try:
                    number = float(qty)
                except ValueError:
                    raise OnhandError("Số lượng Onhand không hợp lệ.") from None
                if not sku or not math.isfinite(number) or number < 0:
                    raise OnhandError("SKU hoặc số lượng Onhand không hợp lệ.")
                rows.append(dict(sku=sku, location=loc, quantity=number))
                if len(rows) > max_rows:
                    raise OnhandError("Onhand tháng đang check vượt giới hạn dòng.")

            read_xlsx(content, requested_sheet=title, max_rows=1000001, row_consumer=consume)
            if columns is None:
                raise OnhandError("File Onhand trống, chưa xác nhận được tiêu đề.")
        if not sheets:
            raise OnhandError("File Onhand không có worksheet.")
    except OnhandError:
        raise
    except Exception:
        raise OnhandError("Không đọc được đầy đủ file Excel Onhand.") from None
    return rows


def fetch(
    data_dir,
    site,
    month,
    zones,
    max_rows,
    *,
    cancelled=None,
    transport=None,
    timeout=600,
    clock=time.time,
    monotonic=time.monotonic,
    sleep=time.sleep,
):
    from . import wms_sessions

    if site not in ("VNDB", "VNDL") or type(month) is not int or not 1 <= month <= 12:
        raise OnhandError("Kho hoặc tháng Onhand không hợp lệ.")
    transport = transport or wms_sessions.desktop_opener(site)
    if transport is None or transport.site != site:
        raise OnhandError("Chưa có kết nối Onhand đúng kho.")
    directory = Path(data_dir) / "gap-onhand"
    directory.mkdir(parents=True, exist_ok=True)
    pending = directory / f"pending-{site}.json"
    journal = ExportJournal(pending)

    def check():
        if cancelled and cancelled():
            raise OnhandError("Lượt check gap đã dừng hoặc được thay thế.")

    check()
    now = int(clock())
    try:
        state = journal.resume()
    except ValueError:
        raise OnhandError(
            "Trạng thái Onhand đang chờ bị hỏng; cần kiểm tra trước khi tạo lại."
        ) from None
    if state is not None:
        if state.get("phase") == "invalid-task-id":
            raise OnhandError(
                "WMS đã trả mã tác vụ Onhand không hợp lệ; cần đối chiếu Report Center trước khi tiếp tục."
            )
        if (
            not isinstance(state, dict)
            or state.get("site") != site
            or type(state.get("created")) is not int
            or type(state.get("start")) is not int
            or type(state.get("month")) is not int
            or not 1 <= state["month"] <= 12
            or not isinstance(state.get("previous"), list)
            or any(
                not isinstance(key, str) or not re.fullmatch(r"RC[0-9]{1,40}", key)
                for key in state["previous"]
            )
            or state.get("task_id") is not None
            and (
                not isinstance(state["task_id"], str)
                or not re.fullmatch(r"RC[0-9]{1,40}", state["task_id"])
            )
        ):
            raise OnhandError("Trạng thái Onhand đang chờ không hợp lệ; chưa tạo thêm export.")
        if now < state["created"]:
            raise OnhandError("Giờ máy thay đổi; kiểm tra thời gian trước khi tiếp tục Onhand.")
        if state["month"] != month or now - state["created"] > 3600:
            # A previous month's/hour's inventory is not a valid new snapshot.
            # Preserve the small journal and start a fresh export, excluding all
            # existing tasks (including the expired one) from candidate matching.
            pending.replace(directory / f"expired-{site}-{uuid.uuid4().hex}.json")
            state = None
    if state is None:
        start = now - 7 * 86400
        previous = tasks(transport, start, now)
        check()
        state = dict(site=site, month=month, created=now, start=start, previous=list(previous))

        def create():
            result = transport.create_onhand_export()
            if (
                isinstance(result, dict)
                and type(result.get("retcode")) is int
                and result["retcode"] != 0
            ):
                raise OnhandError(
                    "WMS từ chối tạo Onhand; thử lại sau khi kiểm tra phiên.",
                    definitive_rejection=True,
                    retcode=result["retcode"],
                )
            if (
                not isinstance(result, dict)
                or type(result.get("retcode")) is not int
                or result["retcode"] != 0
                or not isinstance(result.get("data"), dict)
            ):
                raise OnhandError("WMS chưa xác nhận tạo Onhand; chưa tải file cũ thay thế.")
            return result

        try:
            result = journal.create(state, create)
        except OnhandError:
            raise
        except Exception as error:
            message = (
                "WMS từ chối tạo Onhand; kiểm tra phiên rồi thử lại."
                if state["phase"] == "rejected"
                else "Chưa xác nhận tạo Onhand; lượt chờ đã lưu, không tự tạo trùng."
            )
            raise OnhandError(message) from error
        data = result.get("data")
        task_id = data.get("task_id") if isinstance(data, dict) else None
        if task_id is not None:
            if (
                not isinstance(task_id, str)
                or not re.fullmatch(r"RC[0-9]{1,40}", task_id)
                or task_id in previous
            ):
                state["phase"] = "invalid-task-id"
                journal.save(state)
                raise OnhandError("WMS trả mã tác vụ Onhand không hợp lệ; chưa chọn file.")
            state["task_id"] = task_id
            journal.save(state)
    deadline = monotonic() + timeout
    tracker = CandidateTracker(state.get("task_id"), state.get("candidates", ()))
    while monotonic() < deadline:
        check()
        current = tasks(transport, state["start"], int(clock()))
        matches = {
            key: row
            for key, row in current.items()
            if key not in state["previous"]
            and (state.get("task_id") is None or key == state["task_id"])
            and row.get("export_module") == 3
            and row.get("task_type") == 86
            and row.get("export_file_name") == f"{key}_{site}_ON-HAND_INVENTORY_MAP.xlsx"
        }
        try:
            row = tracker.observe(matches)
        except AmbiguousExport:
            journal.archive("ambiguous")
            raise OnhandError(
                "Có nhiều file Onhand mới cùng kho; chưa chọn file để tránh nhầm."
            ) from None
        state["candidates"] = sorted(tracker.observed)
        journal.save(state)
        if row:
            check()
            content = transport.onhand_report("download", url=row.get("download_link"))
            rows = inventory(content, site, month, zones, max_rows)
            check()
            # Parsed rows are sufficient for comparison; do not retain the download.
            pending.unlink()
            return rows
        sleep(5)
    raise OnhandError(
        "Onhand chưa hoàn tất; gửi lại check gap để tiếp tục lượt chờ, không tạo trùng."
    )
