"""Prepare WH/SPX mail sheets from RI without changing existing RI/mail flows."""

import io
import json
from pathlib import Path
import re
from urllib.parse import quote
import zipfile

from . import ri_report, ri_sheet, wms_sessions
from .ri_archive import workbook_members
from .ri_filter import RiFilterError, _done_day, parse_done_date
from .spreadsheet_io import read_xlsx

DESTINATIONS = {"wh": ("PGNH_WHs", "Y"), "spx": ("PGNH_SPX", "N")}
COLUMNS = {"VNDB": "F", "VNDL": "J"}


def _extract_orders(content, routes, day):
    """Deduplicate within this export only; retain source order across ZIP parts."""
    target = parse_done_date(day)
    expected = {DESTINATIONS[r][1]: r for r in routes}
    orders = {r: {} for r in routes}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        members = workbook_members(archive)
        books = (archive.read(member) for member in members) if members else (content,)
        for book in books:
            result = read_xlsx(book, max_rows=200001)
            rows = result["rows"]
            if len(result["available_sheets"]) != 1 or not rows:
                raise RiFilterError("RI cần một sheet dữ liệu có tiêu đề; chưa ghi Sheet.")
            headers = [" ".join(str(v).split()).casefold() for v in rows[0]]
            arrival_col = "arrived time" if "arrived time" in headers else "actual arrival time"
            required = ("lm tracking number", "cancel after checking", arrival_col)
            if any(headers.count(name) != 1 for name in required):
                raise RiFilterError("RI thiếu hoặc trùng cột LM Tracking Number, Cancel After Checking hoặc Arrived Time.")
            tracking, cancel, arrival = (headers.index(name) for name in required)
            if headers.count("inbound type") != 1:
                raise RiFilterError("Xuất đơn WH/SPX cần đúng một cột Inbound Type; chưa ghi Sheet.")
            inbound_type = headers.index("inbound type")
            carrier = None
            if "spx" in routes:
                if headers.count("return 3pl") != 1:
                    raise RiFilterError("Xuất đơn SPX cần đúng một cột Return 3PL; chưa ghi Sheet.")
                carrier = headers.index("return 3pl")
            for row in rows[1:]:
                row = row + [""] * max(0, len(headers) - len(row))
                if " ".join(str(row[inbound_type]).split()).casefold() != "failed delivery":
                    continue
                matched_route = expected.get(str(row[cancel]).strip().upper())
                if matched_route is None:
                    continue
                if matched_route == "spx" and " ".join(str(row[carrier]).split()).casefold() != "spx express":
                    continue
                try:
                    actual = _done_day(row[arrival], result.get("date_1904", False))
                except RiFilterError:
                    raise RiFilterError("Actual Arrival Time không hợp lệ; chưa ghi Sheet.") from None
                if actual != target:
                    continue
                code = str(row[tracking]).strip().upper()
                if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,99}", code):
                    raise RiFilterError("RI có mã vận đơn trống hoặc không hợp lệ; chưa ghi Sheet.")
                bucket = orders[matched_route]
                bucket[code] = None
                if len(bucket) > 50000:
                    raise RiFilterError("Có quá nhiều đơn; chưa ghi Sheet.")
    return {r: list(bucket) for r, bucket in orders.items()}


def select_orders(content, route, day):
    """Deduplicate within this export only; retain source order across ZIP parts."""
    return _extract_orders(content, (route,), day)[route]


def workbook_id(data_dir):
    """Reuse the workbook configured for mail, without requiring Gmail credentials."""
    try:
        path = Path(data_dir) / "email-report.json"
        if path.stat().st_size > 1024 * 1024:
            raise ValueError()
        config = json.loads(path.read_text(encoding="utf-8"))
        value = config.get("spreadsheet_id")
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", value):
            raise ValueError()
        return value
    except (OSError, ValueError, AttributeError):
        raise RiFilterError("Chưa có cấu hình Sheet phiếu gửi mail hợp lệ.") from None


def append_orders(session, workbook, route, site, orders):
    """Write only code cells. Existing codes intentionally do not deduplicate."""
    if not orders:
        return 0
    title = DESTINATIONS[route][0]
    column = COLUMNS[site]
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + workbook
    metadata = ri_sheet._get(session, base, fields="sheets.properties")
    matches = [s["properties"] for s in metadata.get("sheets", [])
               if s.get("properties", {}).get("title") == title]
    if len(matches) != 1:
        raise RiFilterError(f"Không tìm thấy đúng tab {title}; chưa ghi Sheet.")
    capacity = matches[0]["gridProperties"]["rowCount"]
    area = f"'{title}'!{column}1:{column}{capacity}"
    values = ri_sheet._get(session, base + "/values/" + quote(area, safe=""),
                           valueRenderOption="FORMULA").get("values", [])
    # Both approved templates have warehouse/header cells above row 16.
    header = " ".join(str(v) for row in values[:15] for v in row).casefold()
    if site.casefold() not in header or "good" not in header:
        raise RiFilterError(f"Cột {column} của {title} không đúng mẫu Good {site}; chưa ghi Sheet.")
    last = max((i + 1 for i, row in enumerate(values) if i >= 15 and any(str(v).strip() for v in row)), default=15)
    end = last + len(orders)
    if end > capacity:
        raise RiFilterError(f"Tab {title} thiếu dòng trống; thêm dòng kèm công thức rồi thử lại.")
    target = f"'{title}'!{column}{last + 1}:{column}{end}"
    # Never retry a write: a lost response may already have committed these codes.
    try:
        response = session.put(base + "/values/" + quote(target, safe=""),
                               params={"valueInputOption": "RAW"},
                               json={"range": target, "majorDimension": "ROWS",
                                     "values": [[code] for code in orders]}, timeout=30)
        if response.status_code != 200 or response.json().get("updatedCells") != len(orders):
            raise ValueError()
    except Exception:
        raise RiFilterError(f"Chưa xác nhận kết quả ghi {target}; kiểm tra vùng này trước khi chạy lại vì có thể đã ghi.") from None
    return len(orders)


def _prepare_pending(pending, day):
    """Keep same-day pending export to resume; clear stale/other-day/corrupt files."""
    if not pending.exists():
        return
    try:
        state = json.loads(pending.read_text(encoding="utf-8"))
        if isinstance(state, dict) and state.get("export_date") == day:
            return
    except (OSError, ValueError):
        pass
    pending.unlink(missing_ok=True)


def run(data_dir, route, day, site=None):
    if (route is not None and route not in DESTINATIONS) or (site is not None and site not in COLUMNS):
        raise RiFilterError("Loại đơn hoặc kho không hợp lệ.")
    routes = (route,) if route is not None else ("wh", "spx")
    parse_done_date(day)
    workbook = workbook_id(data_dir)
    held = ri_report.acquire_sites(site)
    if held is None:
        return {"ok": False, "command": "report.mail_orders", "message": "Đang xử lý RI của kho này; chờ hoàn tất rồi thử lại."}
    results = []
    try:
        with ri_sheet.open_session(data_dir) as session:
            for warehouse in ((site,) if site else ("VNDB", "VNDL")):
                try:
                    with wms_sessions.warehouse_scope(warehouse):
                        transport = wms_sessions.desktop_opener(warehouse)
                        if transport is None:
                            raise RiFilterError(f"Đăng nhập WMS kho {warehouse} trước.")
                        pending = Path(data_dir) / "ri-reports" / f"pending-mail-orders-{warehouse}.json"
                        _prepare_pending(pending, day)
                        _, content = ri_report.export_one(transport, warehouse,
                            pending_path=pending, export_date=day)
                        pending.unlink(missing_ok=True)
                        by_route = (
                            {route: select_orders(content, route, day)}
                            if route is not None
                            else _extract_orders(content, routes, day)
                        )
                    for target_route in routes:
                        count = append_orders(session, workbook, target_route, warehouse, by_route[target_route])
                        message = f"{warehouse}: Đã nối {count} đơn {target_route.upper()} ngày {day} vào {DESTINATIONS[target_route][0]} cột {COLUMNS[warehouse]}."
                        results.append({"site": warehouse, "route": target_route, "ok": True, "count": count, "message": message})
                except (RiFilterError, ri_report.ReportError) as error:
                    results.append({"site": warehouse, "ok": False, "message": f"{warehouse}: {error}"})
                except Exception:
                    results.append({"site": warehouse, "ok": False, "message": f"{warehouse}: Không hoàn tất; kiểm tra kết nối và kết quả Sheet trước khi thử lại riêng kho này."})
    finally:
        ri_report.release_sites(held)
    return {"ok": all(r["ok"] for r in results), "command": "report.mail_orders",
            "message": "\n".join(r["message"] for r in results) + "\nChưa gửi mail.",
            "data": {"reports": results}}
