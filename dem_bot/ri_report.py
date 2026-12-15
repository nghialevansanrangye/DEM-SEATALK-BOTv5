"""Create fresh RI exports with the active WMS session, then deliver once."""

import base64
import json
from pathlib import Path
import re
import threading
import time
import uuid
import zipfile
from datetime import datetime, time as day_time, timedelta, timezone
from urllib.error import HTTPError

from . import report_protocol, seatalk, wms_sessions, ri_sheet, ri_archive, performance
from .ri_filter import RiFilterError, parse_done_date, validate_return_3pl
from .ri_options import validate_filters
from .report_jobs import ExportJournal, CandidateTracker, AmbiguousExport
from .errors import RemoteOperationError

_RUN_LOCK = threading.Lock()
_SITE_LOCKS = {site: threading.Lock() for site in ("VNDB", "VNDL")}


def acquire_sites(site=None):
    """Reserve import/rack work atomically; unrelated warehouses can proceed."""
    sites = (site,) if site else ("VNDB", "VNDL")
    if any(value not in _SITE_LOCKS for value in sites):
        raise ReportError("Kho RI không hợp lệ.")
    if not _RUN_LOCK.acquire(blocking=False):
        return None
    held = []
    try:
        for value in sites:
            lock = _SITE_LOCKS[value]
            if not lock.acquire(blocking=False):
                for previous in held:
                    previous.release()
                return None
            held.append(lock)
        return held
    finally:
        _RUN_LOCK.release()


def release_sites(held):
    for lock in reversed(held):
        lock.release()


class ReportError(RemoteOperationError):
    pass


def _call(transport, operation, **params):
    stage = {
        "list": "đọc Report Center",
        "create": "tạo báo cáo RI",
        "download": "tải file RI",
    }.get(operation, "đọc dữ liệu RI")
    try:
        result = transport.ri_report(operation, **params)
    except HTTPError as error:
        code = error.code
        error.close()
        hint = " Bấm Đăng nhập WMS trong app rồi thử lại." if code == 401 else ""
        raise ReportError(
            f"WMS từ chối {stage}: HTTP {code}.{hint}",
            definitive_rejection=code in (400, 401, 403, 404, 405, 413, 415, 422, 429),
            http_status=code,
        ) from error
    except Exception:
        raise ReportError("Không xác nhận được yêu cầu WMS; không tự tạo lại tác vụ.") from None
    if not isinstance(result, dict) or result.get("error"):
        if isinstance(result, dict) and result.get("error") == "SIZE":
            raise ReportError("Báo cáo vượt giới hạn dung lượng; kiểm tra Report Center.")
        raise ReportError("WMS chưa hoàn tất yêu cầu hoặc phiên/kho đã đổi; không tự thử lại.")
    if type(result.get("status")) is not int or not 200 <= result["status"] < 300:
        code = result.get("status")
        detail = f" HTTP {code}" if type(code) is int and 100 <= code <= 599 else ""
        raise ReportError(
            f"WMS từ chối {stage}.{detail} Kiểm tra phiên WMS của kho đang xử lý.",
            definitive_rejection=code in (400, 401, 403, 404, 405, 413, 415, 422, 429),
            http_status=code,
        )
    body = result.get("body")
    if not isinstance(body, str):
        raise ReportError("Phản hồi WMS không hợp lệ.")
    if operation == "download":
        try:
            if len(body) > report_protocol.MAX_FILE_BYTES * 4 // 3 + 4:
                raise ValueError()
            content = base64.b64decode(body, validate=True)
            if not content or len(content) > report_protocol.MAX_FILE_BYTES:
                raise ValueError()
            ri_archive.validate(content)
        except (ValueError, zipfile.BadZipFile):
            raise ReportError("WMS không trả file Excel hợp lệ hoặc file vượt giới hạn.") from None
        return content
    try:
        if len(body.encode("utf-8")) > report_protocol.MAX_JSON_BYTES:
            raise ValueError()
        data = json.loads(body)
    except (ValueError, TypeError):
        raise ReportError(f"Phản hồi {stage} không phải JSON hợp lệ.") from None
    if isinstance(data, dict) and type(data.get("retcode")) is int and data["retcode"] != 0:
        code = data["retcode"]
        hint = (
            " Phiên kho chưa được WMS chấp nhận; bấm Đăng nhập WMS trong app rồi thử lại."
            if code == -224011
            else " Chưa xác nhận hoàn tất; kiểm tra Report Center."
        )
        raise ReportError(
            f"WMS từ chối {stage}: mã {code}.{hint}", definitive_rejection=True, retcode=code
        )
    if (
        not isinstance(data, dict)
        or type(data.get("retcode")) is not int
        or data["retcode"] != 0
        or not isinstance(data.get("data"), dict)
    ):
        raise ReportError(f"WMS chưa trả đủ dữ liệu khi {stage}.")
    return data["data"]


def _tasks(transport, start, end):
    rows = {}
    total = None
    for page in range(1, 101):
        data = _call(transport, "list", start=start, end=end, page=page)
        items, count = data.get("list"), data.get("total")
        if (
            not isinstance(items, list)
            or type(count) is not int
            or not 0 <= count <= 10000
            or len(items) > 100
            or (total is not None and total != count)
        ):
            raise ReportError(
                "Danh sách tác vụ thay đổi khi phân trang hoặc không hợp lệ; chưa chọn file."
            )
        total = count
        for row in items:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("task_id"), str)
                or not re.fullmatch(r"RC[0-9]{1,40}", row["task_id"])
                or row["task_id"] in rows
            ):
                raise ReportError("Danh sách tác vụ thiếu mã hoặc bị lặp; chưa chọn file.")
            rows[row["task_id"]] = row
        if len(rows) == total:
            return rows
        if not items or len(rows) > total:
            break
    raise ReportError("Chưa đọc đủ danh sách tác vụ; không lấy file cũ thay thế.")


def export_one(
    transport,
    site,
    *,
    clock=time.time,
    monotonic=time.monotonic,
    sleep=time.sleep,
    timeout=600,
    pending_path=None,
    export_days=30,
    export_date=None,
):
    if type(export_days) is not int or export_days not in (7, 30, 90):
        raise ReportError("Chỉ hỗ trợ xuất RI 7, 30 hoặc 90 ngày.")
    date_params = None
    if export_date is not None:
        day = parse_done_date(export_date)
        beginning = int(datetime.combine(day, day_time(), timezone(timedelta(hours=7))).timestamp())
        date_params = dict(start=beginning, end=beginning + 86399, date_reference=2)
    # Snapshot before POST. Never infer freshness solely from the newest row.
    snapshot_end = int(clock())
    start = snapshot_end - 7 * 86400
    pending = Path(pending_path) if pending_path else None
    journal = ExportJournal(pending)
    expected_id = None
    try:
        state = journal.resume()
    except (ValueError, TypeError):
        raise ReportError("Lượt xuất đang lưu không hợp lệ; chưa tạo tác vụ khác.") from None
    if state is not None:
        try:
            if (
                state["site"] != site
                or type(state["start"]) is not int
                or not isinstance(state["previous"], list)
                or any(
                    not isinstance(value, str) or not re.fullmatch(r"RC[0-9]{1,40}", value)
                    for value in state["previous"]
                )
                or snapshot_end <= state["start"]
            ):
                raise ValueError()
            previous = set(state["previous"])
            expected_id = state.get("task_id")
            if expected_id is not None and (
                not isinstance(expected_id, str)
                or not re.fullmatch(r"RC[0-9]{1,40}", expected_id)
                or expected_id in previous
            ):
                raise ValueError()
            if snapshot_end - state["start"] > report_protocol.DAYS_30:
                # Only export attempts expire. Sheet/stock write receipts are
                # separate and must never be cleared by report recovery.
                journal.archive("expired")
                state, expected_id = None, None
            else:
                if state.get("phase") == "invalid-task-id":
                    raise ReportError(
                        "WMS đã trả mã tác vụ RI không hợp lệ; cần đối chiếu Report Center trước khi tiếp tục."
                    )
                if (
                    state.get("export_days", 30) != export_days
                    or state.get("export_date") != export_date
                ):
                    raise ReportError(
                        "Có lượt xuất đang chờ với khoảng thời gian khác. Hoàn tất lệnh cũ trước khi đổi khoảng thời gian."
                    )
                start = state["start"]
        except ReportError:
            raise
        except (ValueError, KeyError, TypeError):
            raise ReportError(
                "Lượt xuất đang lưu không hợp lệ hoặc quá cũ; chưa tạo tác vụ khác."
            ) from None
    if state is None:
        previous = _tasks(transport, start, snapshot_end)
        created = int(clock())
        state = {
            "site": site,
            "start": start,
            "previous": list(previous),
            "export_days": export_days,
        }
        if export_date is not None:
            state["export_date"] = export_date
        # Persist before POST: an uncertain response must never create duplicates.
        response = journal.create(
            state,
            lambda: _call(
                transport,
                "create",
                **(date_params or dict(start=created - export_days * 86400, end=created)),
            ),
        )
        task_id = response.get("task_id")
        if task_id is not None:
            if (
                not isinstance(task_id, str)
                or not re.fullmatch(r"RC[0-9]{1,40}", task_id)
                or task_id in previous
            ):
                state["phase"] = "invalid-task-id"
                journal.save(state)
                raise ReportError("WMS trả mã tác vụ RI không hợp lệ; chưa chọn file.")
            expected_id = task_id
            state["task_id"] = expected_id
            journal.save(state)
    deadline = monotonic() + timeout
    tracker = CandidateTracker(expected_id, state.get("candidates", ()))
    candidates = tracker.observed
    while monotonic() < deadline:
        current = _tasks(transport, start, int(clock()))
        matched = {}
        for task_id, row in current.items():
            if expected_id is not None and task_id != expected_id:
                continue
            if task_id in previous or row.get("export_module") != 11 or row.get("task_type") != 201:
                continue
            if (
                type(row.get("ctime")) is not int
                # Freshness is established by absence from the complete pre-POST
                # snapshot, not a comparison of independent server/client clocks.
                or row["ctime"] < start
                or row.get("export_file_name")
                not in (
                    f"{task_id}_{site}_RI_ORDER_REPORT.xlsx",
                    f"{task_id}_{site}_RI_ORDER_REPORT.zip",
                )
            ):
                continue
            matched[task_id] = row
        try:
            row = tracker.observe(matched)
        except AmbiguousExport:
            journal.archive("ambiguous")
            raise ReportError(
                "Có nhiều tác vụ RI mới cùng kho; chưa tải file hoặc ghi Sheet. "
                "Đã bỏ lượt chờ bị trùng tác vụ; gửi lại lệnh để tạo lượt mới."
            ) from None
        state["candidates"] = sorted(candidates)
        journal.save(state)
        if row:
            try:
                url = report_protocol.validate_download_url(row.get("download_link"))
            except ValueError:
                raise ReportError("Tác vụ hoàn tất nhưng đường dẫn tải không hợp lệ.") from None
            content = _call(transport, "download", url=url)
            return row["export_file_name"], content
        sleep(5)
    detail = (
        f"đã thấy tác vụ {next(iter(candidates))}, chưa xác nhận tải được"
        if candidates
        else "chưa nhận diện được tác vụ RI mới của kho"
    )
    raise ReportError(
        f"Hết thời gian chờ: {detail}. "
        "Gửi lại lệnh xuất để tiếp tục lượt đã lưu, không tạo trùng tác vụ."
        if pending
        else f"Hết thời gian chờ: {detail}."
    )


def run(data_dir, site=None, done_date=None, return_3pl=None, filters=None, export_days=30, restore=False, preview=False):
    if restore and (site not in ("VNDL", "VNDB") or not (filters or {}).get("done")):
        raise ReportError("Nhập lại cần một kho và ngày Done cụ thể.")
    if type(export_days) is not int or export_days not in (7, 30, 90):
        raise ReportError("Chỉ hỗ trợ xuất RI 7, 30 hoặc 90 ngày.")
    if filters is not None:
        try:
            validate_filters(filters)
            if return_3pl is not None:
                raise ValueError("Không trộn bộ lọc tùy chọn với tham số lọc cũ.")
        except ValueError as error:
            raise ReportError(str(error)) from None
    try:
        validate_return_3pl(return_3pl, done_date)
    except RiFilterError as error:
        raise ReportError(str(error)) from None
    if done_date is not None:
        try:
            parse_done_date(done_date)
        except RiFilterError as error:
            raise ReportError(str(error)) from None
    held = acquire_sites(site)
    if held is None:
        raise ReportError("Đang có lượt xuất báo cáo; chờ lượt đó hoàn tất.")
    try:
        if seatalk.load_config(data_dir) is None:
            raise ReportError("Chưa bật nơi nhận SeaTalk; cấu hình SeaTalk trước khi xuất.")
        results = []
        for warehouse in ((site,) if site else ("VNDL", "VNDB")):
            path = None
            stage = "kết nối WMS/chọn kho"
            try:
                with wms_sessions.warehouse_scope(warehouse):
                    transport = wms_sessions.desktop_opener(warehouse)
                    if transport is None or not callable(getattr(transport, "ri_report", None)):
                        raise ReportError(
                            "Bấm Đăng nhập WMS trong app để kết nối, rồi cập nhật Sheet lại."
                        )
                    stage = "xuất/tải báo cáo WMS"
                    pending = Path(data_dir) / "ri-reports" / f"pending-{warehouse}.json"
                    export_options = {"export_days": export_days} if export_days != 30 else {}
                    # The positional date selects the export interval. Done Time
                    # is a file predicate and must not narrow a requested period.
                    export_date = done_date
                    if export_date:
                        export_options["export_date"] = export_date
                    with performance.measure(data_dir, "ri.export." + warehouse):
                        name, content = export_one(
                            transport, warehouse, pending_path=pending, **export_options
                        )
                stage = "lưu file báo cáo trên máy"
                folder = Path(data_dir) / "ri-reports" / uuid.uuid4().hex
                folder.mkdir(parents=True)
                path = folder / name
                path.write_bytes(content)
                pending.unlink(missing_ok=True)
                # A positional date selects the export interval, not a second
                # Done Time filter. Keep the usual Damage/Box/RS-or-blank rule.
                options = {}
                if return_3pl:
                    options["filters"] = {
                        "quality": "damage",
                        "box": "co",
                        "loc": "RS,TRONG",
                        "3pl": return_3pl,
                    }
                if filters is not None:
                    options["filters"] = filters
                stage = "đọc/ghi Google Sheet"
                if restore:
                    options["restore"] = True
                if preview:
                    options["preview"] = True
                with performance.measure(data_dir, "ri.sheet." + warehouse):
                    written = ri_sheet.append_report(data_dir, warehouse, content, **options)
                # Keep failed imports for recovery, but remove successfully processed downloads.
                try:
                    path.unlink()
                    folder.rmdir()
                except OSError:
                    pass  # Sheet is committed; cleanup must not turn success into failure.
                path = None
                message = (
                    f"{warehouse}: Đã dán vào Sheet — Tổng WMS Qty: {written['wms_qty']} | SKU: {written['sku_count']}."
                    if written["count"]
                    else f"{warehouse}: Không có dữ liệu mới để dán — Tổng WMS Qty: 0 | SKU: 0."
                )
                if written.get("already_done"):
                    message = f"{warehouse}: file này đã được ghi trước đó; không thêm trùng."
                elif written.get("destinations"):
                    message += " " + " | ".join(
                        ("Missing" if d["kind"] == "missing" else "Damage") + f": {d['count']} dòng"
                        for d in written["destinations"]
                    )
                message = (
                    f"RI ngày {export_date} — {message}"
                    if export_date
                    else f"RI {export_days} ngày — {message}"
                )
                if written.get("conflicts"):
                    message += f" Cần đối chiếu {len(written['conflicts'])} dòng: " + " | ".join(
                        f"{item['tracking']} / {item['sku']}: {item['reason']}"
                        for item in written["conflicts"][:10]
                    )
                if written.get("preserved_count"):
                    message += f" Giữ nguyên {written['preserved_count']} dòng đã sửa trên Sheet."
                if written.get("restored_count"):
                    message += f" Khôi phục {written['restored_count']} dòng đã xóa."
                if preview:
                    message = (f"{warehouse}: Xem trước — dự kiến thêm {written['count']} dòng, "
                               f"trong đó khôi phục {written.get('restored_count', 0)} dòng; "
                               f"giữ {written.get('existing_count', 0)} dòng hiện có; "
                               f"cần đối chiếu {len(written.get('conflicts', []))} dòng. Chưa ghi Sheet. "
                               + " | ".join(f"{r['tracking']} / {r['sku']}: {r['reason']}" for r in written.get('conflicts', [])[:10]))
                if return_3pl:
                    message = f"Return 3PL {return_3pl} — {message}"
                if filters is not None:
                    applied = {**filters, "quality": "damage"}
                    message = (
                        "Lọc "
                        + " ".join(f"{k}={v}" for k, v in sorted(applied.items()))
                        + " — "
                        + message
                    )
                results.append(
                    {
                        "site": warehouse,
                        "ok": True,
                        "file": None,
                        "message": message,
                        "sheet": written,
                    }
                )
            except (ReportError, seatalk.SeaTalkError, RiFilterError) as error:
                results.append(
                    {
                        "site": warehouse,
                        "ok": False,
                        "file": str(path) if path else None,
                        "message": f"{warehouse}: {error}",
                    }
                )
            except Exception as error:
                # Expose only recognized status codes, never arbitrary exception
                # text that may contain cookies, signed URLs or response bodies.
                http = re.fullmatch(
                    r"WMS từ chối HTTP (\d{3})\. Đăng nhập hoặc chọn lại kho trong app\.",
                    str(error),
                )
                detail = (
                    f"WMS từ chối HTTP {http[1]}. Đăng nhập lại WMS trong app, "
                    f"chọn kho {warehouse}, rồi gửi lại lệnh cập nhật Sheet."
                    if http
                    else f"Lỗi {type(error).__name__} tại bước {stage}."
                )
                results.append(
                    {
                        "site": warehouse,
                        "ok": False,
                        "file": str(path) if path else None,
                        "message": f"{warehouse}: {detail}",
                    }
                )
        return {
            "ok": all(row["ok"] for row in results),
            "command": "report.export",
            "message": "\n".join(row["message"] for row in results),
            "data": {"reports": results},
        }
    finally:
        release_sites(held)
