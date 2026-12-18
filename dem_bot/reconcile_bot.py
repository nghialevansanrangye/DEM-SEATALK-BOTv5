"""Durable reconciliation jobs; WMS/Sheets are read-only and delivery is SeaTalk only."""

import csv
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import io
import json
import math
from contextlib import closing
from contextvars import ContextVar
from pathlib import Path
import re
import sqlite3
import threading
import time
import unicodedata
from collections import Counter
import uuid
import hashlib
from typing import Any
from logging import LogRecord
from logging.handlers import RotatingFileHandler

from . import wms_search, onhand_report, performance
from . import wms_sessions
from . import seatalk
from .sheet_source import SheetSourceError, read_sheets

LABELS = {
    "match": "Khớp",
    "quantity": "Lệch số lượng",
    "missing": "Thiếu trên WMS",
    "wms-only": "Chỉ có trên WMS",
}
GAP_ZONES = frozenset({"DBC", "DRT", "DWH", "DMT", "EBD"})
reply_destination = ContextVar("reconcile_reply_destination", default=None)


def settings(data_dir):
    """Source and schedule settings are separate from channel credentials."""
    path = Path(data_dir) / "bot.json"
    if not path.exists():
        return {}
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(config, dict) or type(config.get("enabled")) is not bool:
            raise ValueError()
        sites = config.get("sites", config.get("daily_sites", ["VNDB", "VNDL"]))
        if (
            not isinstance(sites, list)
            or not 1 <= len(sites) <= 2
            or any(site not in ("VNDL", "VNDB") for site in sites)
            or len(set(sites)) != len(sites)
            or type(config.get("private_sheet", True)) is not bool
        ):
            raise ValueError()
        return {**config, "sites": sites, "private_sheet": config.get("private_sheet", True)}
    except (ValueError, OSError):
        return {
            "enabled": False,
            "error": "Cấu hình bot không hợp lệ; chạy lại CAU_HINH_SHEET.bat.",
        }


def initialize(cx):
    cx.execute("""CREATE TABLE IF NOT EXISTS reconcile_jobs (
        owner TEXT NOT NULL, site TEXT NOT NULL, generation INTEGER NOT NULL,
        due REAL NOT NULL, state TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
        report_file TEXT NOT NULL DEFAULT '',
        origin TEXT NOT NULL DEFAULT 'legacy',
        reply_group_id TEXT NOT NULL DEFAULT '',
        reply_thread_id TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(owner,site))""")
    columns = {row[1] for row in cx.execute("PRAGMA table_info(reconcile_jobs)")}
    if "phase" not in columns:
        cx.execute("ALTER TABLE reconcile_jobs ADD COLUMN phase TEXT NOT NULL DEFAULT ''")
    if "report_file" not in columns:
        cx.execute("ALTER TABLE reconcile_jobs ADD COLUMN report_file TEXT NOT NULL DEFAULT ''")
    if "origin" not in columns:
        cx.execute("ALTER TABLE reconcile_jobs ADD COLUMN origin TEXT NOT NULL DEFAULT 'legacy'")
    if "reply_group_id" not in columns:
        cx.execute("ALTER TABLE reconcile_jobs ADD COLUMN reply_group_id TEXT NOT NULL DEFAULT ''")
    if "reply_thread_id" not in columns:
        cx.execute("ALTER TABLE reconcile_jobs ADD COLUMN reply_thread_id TEXT NOT NULL DEFAULT ''")


def enqueue(
    cx,
    owner,
    site,
    now=None,
    delay=0,
    origin="manual",
    reply_group_id="",
    reply_thread_id="",
):
    """Coalesce explicit local/SeaTalk requests in their caller transaction."""
    destination = reply_destination.get()
    if destination is not None and not reply_group_id and not reply_thread_id:
        reply_group_id, reply_thread_id = destination
        origin = "seatalk"
    if site not in ("VNDB", "VNDL") or not isinstance(owner, str) or not owner:
        raise ValueError("Kho/phiên kiểm tra không hợp lệ.")
    if not isinstance(delay, (int, float)) or not math.isfinite(delay) or delay < 0:
        raise ValueError("Thời gian chờ không hợp lệ.")
    if now is not None and (not isinstance(now, (int, float)) or not math.isfinite(now)):
        raise ValueError("Thời điểm kiểm tra không hợp lệ.")
    if origin not in ("manual", "seatalk"):
        raise ValueError("Nguồn yêu cầu kiểm tra không hợp lệ.")
    for value in (reply_group_id, reply_thread_id):
        if not isinstance(value, str):
            raise ValueError("Luồng phản hồi SeaTalk không hợp lệ.")
        if value and (
            len(value) > 512 or any(ord(char) < 33 or ord(char) == 127 for char in value)
        ):
            raise ValueError("Luồng phản hồi SeaTalk không hợp lệ.")
    if bool(reply_group_id) != bool(reply_thread_id):
        raise ValueError("Cần đủ nhóm và luồng phản hồi SeaTalk.")
    initialize(cx)
    cx.execute(
        """INSERT INTO reconcile_jobs
        (owner,site,generation,due,state,origin,reply_group_id,reply_thread_id)
        VALUES(?,?,1,?,'pending',?,?,?) ON CONFLICT(owner,site) DO UPDATE SET
        generation=generation+1,due=excluded.due,state='pending',detail='',report_file='',phase='',
        origin=excluded.origin,reply_group_id=excluded.reply_group_id,
        reply_thread_id=excluded.reply_thread_id""",
        (
            owner,
            site,
            (time.time() if now is None else now) + delay,
            origin,
            reply_group_id,
            reply_thread_id,
        ),
    )


def status(db, owner):
    with closing(sqlite3.connect(db)) as cx, cx:
        initialize(cx)
        return [
            dict(zip(("site", "due", "state", "detail", "report_file"), row))
            for row in cx.execute(
                "SELECT site,due,state,detail,report_file FROM reconcile_jobs WHERE owner=?",
                (owner,),
            )
        ]


def norm(value):
    return str(value).strip().upper()


def header(value):
    text = unicodedata.normalize("NFD", norm(value)).replace("Đ", "D")
    return re.sub("[^A-Z0-9]", "", text)


def location(value):
    loc = norm(value)
    parts = loc.split("-")
    month = int(parts[-2]) if len(parts) >= 6 and parts[-2].isdigit() else 0
    if parts[0] not in ("VNDL", "VNDB") or len(parts) < 6 or not parts[1] or not 1 <= month <= 12:
        raise ValueError("Location thiếu kho hoặc tháng 1–12.")
    return loc, parts[0], parts[1], month


def _parse_table(rows, site, max_rows, allow_empty=False):
    aliases = (
        {"SKUID", "SKU"},
        {"LOCATION", "LOCATIONID", "LOC"},
        {"WMSQTY", "ONHANDQTY", "ONHANDQUANTITY", "QUANTITY", "QTY", "SOLUONG"},
    )
    start = next(
        (i for i, row in enumerate(rows) if all(set(map(header, row)) & a for a in aliases)), None
    )
    if start is None:
        raise ValueError("Sheet cần cột Sku, Location_id và WMS Qty (hoặc On-hand Qty/Số lượng).")
    headers = list(map(header, rows[start]))
    columns = [next(i for i, h in enumerate(headers) if h in a) for a in aliases]
    # The inventory template may also contain Actual Qty or other quantities.
    # WMS Qty is the expected quantity; never use the actual-count column.
    if "WMSQTY" in headers:
        columns[2] = headers.index("WMSQTY")
    groups: dict[tuple[int, str, str], float] = {}
    months, zones = set(), set()
    count = 0
    for row in rows[start + 1 :]:
        sku, loc_value, qty = [row[i] if i < len(row) else "" for i in columns]
        # Formatting, dropdown defaults and formula errors in unrelated columns
        # do not turn unused template rows into inventory records.
        if not any(str(v).strip() for v in (sku, loc_value, qty)):
            continue
        if len(row) <= max(columns):
            raise ValueError("Sheet có dòng thiếu cột.")
        loc, warehouse, zone, month = location(loc_value)
        # A shared Sheet can contain both warehouses; validate each row first.
        if not norm(sku) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", str(qty).strip()):
            raise ValueError("Sheet có SKU trống hoặc số lượng không hợp lệ.")
        quantity = float(qty)
        if not math.isfinite(quantity):
            raise ValueError("Số lượng không hợp lệ.")
        count += 1
        if count > max_rows:
            raise ValueError("Sheet vượt giới hạn dòng.")
        if warehouse != site:
            continue
        key = (month, norm(sku), loc)
        groups[key] = groups.get(key, 0) + quantity
        if not math.isfinite(groups[key]):
            raise ValueError("Số lượng cộng gộp không hợp lệ.")
        months.add(month)
        zones.add(zone)
    if not groups and not allow_empty:
        raise ValueError("Sheet không có dữ liệu cho kho đang kiểm tra.")
    return groups, months, zones, count


def parse(rows, site, max_rows=50000):
    groups, months, zones, _ = _parse_table(rows, site, max_rows)
    return groups, months, zones


def parse_sheets(snapshot, site, max_rows=50000, allow_empty=False):
    """Sum every source tab, enforcing one row budget for the whole workbook."""
    groups: dict[tuple[int, str, str], float] = {}
    zones, titles = set(), []
    count = 0
    valid_tables = 0
    for tab in snapshot.tabs:
        if tab.title in titles:
            raise SheetSourceError("Danh sách tab kiểm kê bị trùng.", title=tab.title)
        titles.append(tab.title)
        if not any(any(str(value).strip() for value in row) for row in tab.rows):
            continue
        try:
            parsed, _months, tab_zones, row_count = _parse_table(
                tab.rows, site, max_rows - count, allow_empty=True
            )
        except ValueError as error:
            reason = (
                str(error) if str(error) in SAFE_DATA_ERRORS else "Dữ liệu kiểm kê không hợp lệ."
            )
            raise SheetSourceError(reason, title=tab.title) from None
        count += row_count
        valid_tables += 1
        zones.update(tab_zones)
        for key, quantity in parsed.items():
            groups[key] = groups.get(key, 0) + quantity
            if not math.isfinite(groups[key]):
                raise SheetSourceError("Số lượng cộng gộp không hợp lệ.", title=tab.title)
    if not groups and not (allow_empty and valid_tables):
        raise SheetSourceError("Các tab không có dữ liệu cho kho đang kiểm tra.")
    return groups, zones, tuple(titles)


def current_month(now=None):
    """Calendar month in Vietnam, fixed once for each comparison run."""
    vietnam = dt.timezone(dt.timedelta(hours=7))
    moment = dt.datetime.now(vietnam) if now is None else now.astimezone(vietnam)
    return moment.month


def compare(expected, zones, rows, site, month=None):
    month = current_month() if month is None else month
    if type(month) is not int or not 1 <= month <= 12:
        raise ValueError("Tháng đối chiếu không hợp lệ.")
    scopes = {(site, zone) for zone in zones}
    expected = {
        key: qty
        for key, qty in expected.items()
        if key[0] == month and location(key[2])[1:3] in scopes
    }
    actual: dict[tuple[int, str, str], float] = {}
    for row in rows:
        if norm(row["location"]).split("-")[0] != site:
            raise ValueError("WMS trả sai kho.")
        try:
            loc, _, zone, loc_month = location(row["location"])
        except ValueError:
            continue
        if zone not in zones or loc_month != month:
            continue
        quantity = float(row["quantity"])
        if quantity < 0 or not math.isfinite(quantity):
            raise ValueError("Số lượng WMS không hợp lệ.")
        key = (loc_month, norm(row["sku"]), loc)
        actual[key] = actual.get(key, 0) + quantity
    result = []
    for key in sorted(expected.keys() | actual.keys()):
        f, a = expected.get(key), actual.get(key)
        delta = (a or 0) - (f or 0)
        kind = (
            "wms-only"
            if f is None
            else "missing" if a is None else "match" if abs(delta) < 1e-9 else "quantity"
        )
        result.append((*key, f, a, delta, kind))
    return result


def report(
    site,
    result,
    zones=None,
    month=None,
    sources=(),
    skipped=(),
    sku_totals=False,
    location_results=None,
):
    """Display the compared inventory fields; source metadata stays out of reports."""
    counts = Counter(row[-1] for row in result)
    differences = [row for row in result if row[-1] != "match"]
    location_gaps: dict[str, list[Any]] = {}
    if sku_totals and location_results is not None:
        for row in location_results:
            if abs(row[5]) >= 1e-9:
                location_gaps.setdefault(row[1], []).append(row)
        differences = [row for row in result if row[-1] != "match" or row[1] in location_gaps]
    summary_labels = (
        ("match", "Khớp"),
        ("wms-only", "File thiếu"),
        ("missing", "WMS thiếu"),
        ("quantity", "Lệch Qty"),
    )
    lines = [" · ".join(f"{label}: {counts[kind]} dòng" for kind, label in summary_labels)]
    if sku_totals:
        lines[0] = lines[0].replace(" dòng", " SKU")
        zone_order = ("DBC", "DRT", "DWH", "DMT", "EBD")
        ordered_zones = [zone for zone in zone_order if zone in zones]
        ordered_zones.extend(sorted(set(zones) - set(zone_order)))
        lines.insert(0, f"T.{month} : {','.join(ordered_zones)}")
        if location_results is not None:
            lines.append(f"Lệch theo location: {len(location_gaps)} SKU (kể cả tổng Qty khớp)")
    for row in differences[:5]:
        file_qty = "0" if row[3] is None else str(row[3]).removesuffix(".0")
        wms_qty = "0" if row[4] is None else str(row[4]).removesuffix(".0")
        lines.extend(
            [
                "",
                (
                    _safe_title(row[1])
                    if location_results is not None
                    else f"{_safe_title(row[1])} - {_safe_title(row[2])}"
                ),
                f"Sheet {file_qty} / WMS {wms_qty} - {LABELS[row[-1]]}",
            ]
        )
        for detail in location_gaps.get(row[1], []):
            f, a, delta = detail[3] or 0, detail[4] or 0, detail[5]
            side = "WMS" if delta < 0 else "Sheet"
            lines.append(
                f"• {_safe_title(detail[2])}: Sheet {f:g} / WMS {a:g} — {side} thiếu {abs(delta):g}"
            )
    if len(differences) > 5:
        lines.append(
            f"Còn {len(differences) - 5} SKU khác; chi tiết đầy đủ trong báo cáo CSV của bot."
        )
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["SKU", "Location", "Qty file", "Qty WMS"])
    csv_rows = location_results if location_results is not None else differences
    for row in csv_rows:
        if row[-1] == "match":
            continue
        writer.writerow(
            [
                (
                    "'" + value
                    if isinstance(value, str) and value.startswith(("=", "+", "-", "@"))
                    else "" if value is None else value
                )
                for value in (row[1], row[2], row[3], row[4])
            ]
        )
    return "\n".join(lines), output.getvalue()


def compare_skus(expected, zones, rows, site, month):
    """Compare SKU totals across all selected locations on both sides."""
    scopes = {(site, zone) for zone in zones}
    scoped = {
        key: qty
        for key, qty in expected.items()
        if key[0] == month and location(key[2])[1:3] in scopes
    }
    entries = compare(scoped, zones, rows, site, month)
    grouped: dict[str, Any] = {}
    for _, sku, loc, file_qty, wms_qty, _, _ in entries:
        item = grouped.setdefault(sku, [[], [], set()])
        if file_qty is not None:
            item[0].append(file_qty)
        if wms_qty is not None:
            item[1].append(wms_qty)
        item[2].add(loc)
    result = []
    for sku, (file_values, wms_values, locations) in sorted(grouped.items()):
        f = math.fsum(file_values) if file_values else None
        a = math.fsum(wms_values) if wms_values else None
        delta = (a or 0) - (f or 0)
        if not math.isfinite(delta):
            raise ValueError("Số lượng cộng gộp không hợp lệ.")
        kind = (
            "wms-only"
            if f is None
            else "missing" if a is None else "match" if abs(delta) < 1e-9 else "quantity"
        )
        result.append((month, sku, "; ".join(sorted(locations)), f, a, delta, kind))
    return result


def fetch_scope_inventory(site, zones, max_rows, max_bytes, cancelled=None):
    """Read complete fresh zones, including SKUs/locations absent from the Sheet.

    Never fall back to Sheet-only SKU reads: that cannot establish whether an
    unlisted SKU is present. Any failed zone aborts the entire comparison.
    """
    if not zones:
        raise ValueError("Chưa có zone để đối chiếu.")
    rows, scanned = [], 0
    for zone in sorted(set(zones)):
        if cancelled and cancelled():
            raise ValueError("Lượt kiểm tra đã được thay bằng lần lưu mới.")
        remaining = max_rows - scanned
        if remaining <= 0:
            raise ValueError("Kết quả zone vượt giới hạn dòng của bot.")
        try:
            payload = wms_search.search(
                site, [zone], remaining, max_bytes, force=True, page_size=20
            )
        except ValueError as error:
            raise ValueError(f"{site} / zone {zone}: {error}") from error
        batch = payload.get("rows")
        if payload.get("site", site) != site or not isinstance(batch, list):
            raise ValueError("WMS trả sai kho/cấu trúc kết quả zone.")
        count = payload.get("scanned_records", len(batch))
        if type(count) is not int or count < len(batch):
            raise ValueError("Số bản ghi WMS không hợp lệ.")
        scanned += count
        if scanned > max_rows:
            raise ValueError("Kết quả zone vượt giới hạn dòng của bot.")
        rows.extend(batch)
    if cancelled and cancelled():
        raise ValueError("Lượt kiểm tra đã được thay bằng lần lưu mới.")
    return rows


def snapshot_signature(expected, zones, rows, site, month):
    """Compare inventory values, independent of API row order or descriptions."""
    file_rows = sorted(
        (*key, qty)
        for key, qty in expected.items()
        if key[0] == month and location(key[2])[2] in zones
    )
    wms_rows = compare({}, zones, rows, site, month)

    def digest(value):
        return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()

    return {
        "sheet": digest(file_rows),
        "wms": digest(wms_rows),
        "sheet_rows": len(file_rows),
        "wms_rows": len(wms_rows),
        "zones": sorted(zones),
    }


def record_snapshot_check(data_dir, site, month, first, second):
    handler = RotatingFileHandler(
        Path(data_dir) / "gap-snapshots.jsonl",
        maxBytes=2 * 1024 * 1024,
        backupCount=2,
        encoding="utf-8",
    )
    try:
        handler.emit(
            LogRecord(
                "gap",
                20,
                "",
                0,
                json.dumps(
                    {
                        "time": dt.datetime.now(dt.timezone.utc).isoformat(),
                        "site": site,
                        "month": month,
                        "first": first,
                        "second": second,
                        "stable": first == second,
                    }
                ),
                (),
                None,
            )
        )
    finally:
        handler.close()


SAFE_DATA_ERRORS = {
    "Dữ liệu Sheet hoặc WMS chưa ổn định giữa hai lần đọc; chưa công bố số gap. Hãy kiểm tra lại.",
    "Sheet cần cột Sku, Location_id và WMS Qty (hoặc On-hand Qty/Số lượng).",
    "Sheet có dòng thiếu cột.",
    "Số lượng cộng gộp không hợp lệ.",
    "Location thiếu kho hoặc tháng 1–12.",
    "Sheet có SKU trống hoặc số lượng không hợp lệ.",
    "Số lượng không hợp lệ.",
    "Sheet vượt giới hạn dòng.",
    "Sheet không có dữ liệu cho kho đang kiểm tra.",
    "WMS trả sai kho.",
    "WMS từ chối HTTP 401. Phiên có thể hết hạn hoặc thiếu quyền; đăng nhập WMS và kết nối lại phiên đúng kho.",
    "WMS từ chối HTTP 403. Phiên có thể hết hạn hoặc thiếu quyền; đăng nhập WMS và kết nối lại phiên đúng kho.",
    "Tổng bản ghi WMS không hợp lệ hoặc vượt DEM_MAX_ROWS.",
    "WMS không trả JSON; kiểm tra phiên đăng nhập.",
    "Số lượng WMS không hợp lệ.",
    "Sheet quá lớn.",
    "Kết quả zone vượt giới hạn dòng của bot.",
    "WMS trả sai kho/cấu trúc kết quả zone.",
    "Số bản ghi WMS không hợp lệ.",
    "Chưa có zone để đối chiếu.",
}


SAFE_WMS_ERRORS = {
    "Mở đăng nhập WMS rồi kết nối lại.": "Chưa có phiên WMS sẵn sàng. Bấm Mở đăng nhập WMS, đăng nhập và chờ app báo đã tự kết nối.",
    "Chưa xác nhận phiên đăng nhập WMS.": "Chưa có phiên WMS sẵn sàng. Bấm Mở đăng nhập WMS, đăng nhập và chờ app báo đã tự kết nối.",
    "Hãy đăng nhập và mở trang WMS chính thức trong cửa sổ desktop.": "Cửa sổ WMS đang ở trang đăng nhập hoặc đã rời WMS. Mở đăng nhập WMS và hoàn tất đăng nhập.",
    "Cửa sổ đã rời WMS; đăng nhập và kết nối lại.": "Cửa sổ WMS đang ở trang đăng nhập hoặc đã rời WMS. Mở đăng nhập WMS và hoàn tất đăng nhập.",
    "Chưa đọc được phiên WMS trong cửa sổ đăng nhập.": "Chưa đọc được phiên trong cửa sổ WMS. Mở đăng nhập WMS và chờ trang tải xong.",
    "Chưa xác nhận được kho đang chọn trong WMS.": "Chưa nhận diện được kho đang chọn. Mở cửa sổ WMS, chọn VNDB hoặc VNDL và chờ app báo đã tự kết nối.",
    "Không xác nhận được kho WMS. Chọn lại kho rồi kết nối.": "Chưa nhận diện được kho đang chọn. Mở cửa sổ WMS, chọn VNDB hoặc VNDL và chờ app báo đã tự kết nối.",
    "Tài khoản WMS đã đổi; kết nối lại trước khi tra cứu.": "Tài khoản trong cửa sổ WMS đã đổi. Mở đăng nhập WMS và chờ app xác nhận lại tài khoản trước khi gửi check gap.",
    "Phiên WMS đã đổi trong lúc kết nối; thử lại.": "Phiên WMS thay đổi khi đang kết nối. Chờ trang WMS tải xong rồi gửi check gap lại.",
    "Kho WMS đã đổi; kết nối lại kho đang chọn trước khi tra cứu.": "Kho trong WMS đã đổi giữa lượt kiểm tra. Chờ chọn kho xong rồi gửi check gap lại.",
    "Kho WMS đã đổi; chọn đúng kho rồi kết nối lại.": "Kho trong WMS đã đổi giữa lượt kiểm tra. Chờ chọn kho xong rồi gửi check gap lại.",
    "Kho WMS đã đổi trong lúc kiểm tra; chạy lại lượt mới.": "Kho trong WMS đã đổi giữa lượt kiểm tra. Chờ chọn kho xong rồi gửi check gap lại.",
    "Chưa chuyển được kho WMS. Mở cửa sổ WMS, chọn kho cần kiểm tra rồi kết nối lại.": "Bot chưa chuyển được kho bằng menu WMS. Mở WMS, kiểm tra tài khoản có quyền VNDB và VNDL và chọn thử kho bị lỗi.",
    "Chưa chuyển được kho WMS; mở cửa sổ đăng nhập để kiểm tra.": "Bot đã yêu cầu chuyển kho nhưng WMS chưa xác nhận kho mới. Mở WMS, kiểm tra menu kho và chọn thử kho bị lỗi.",
    "WMS chưa chuyển đúng kho yêu cầu.": "WMS chưa xác nhận đúng kho yêu cầu. Mở WMS và kiểm tra kho đang chọn.",
    "WMS trả dữ liệu kho khác; chọn đúng kho rồi kết nối lại.": "WMS trả dữ liệu của kho khác. Mở WMS và kiểm tra kho đang chọn trước khi chạy lại.",
    "Cửa sổ WMS không hoàn tất yêu cầu kiểm tra. Kiểm tra mạng và đăng nhập lại.": "Yêu cầu kiểm tra phiên WMS không hoàn tất. Mở WMS, kiểm tra trang có tải được dữ liệu và mạng đang dùng.",
    "WMS không trả JSON hợp lệ khi kiểm tra phiên.": "WMS không trả dữ liệu kiểm tra phiên hợp lệ. Mở WMS, kiểm tra trang đã đăng nhập và tải được tồn kho.",
    "WMS chưa xác nhận phiên đăng nhập.": "WMS chưa chấp nhận phiên đăng nhập. Mở WMS và kiểm tra trang đã đăng nhập và tải được tồn kho.",
}
for _closed_message in (
    "Cửa sổ WMS đã đóng; mở đăng nhập để kết nối lại.",
    "Cửa sổ WMS đã đóng.",
    "Cửa sổ WMS đã đóng hoặc chưa sẵn sàng.",
    "Cửa sổ WMS đã đóng trong lúc kết nối.",
):
    SAFE_WMS_ERRORS[_closed_message] = (
        "Cửa sổ WMS đã đóng hoặc chưa sẵn sàng. Bấm Mở đăng nhập WMS và chờ app báo đã tự kết nối."
    )


def _safe_wms_failure(error):
    """Return only fixed local messages and bounded numeric service codes."""
    if isinstance(error, wms_sessions.WmsSessionError):
        message = str(error)
        if re.fullmatch(
            r"WMS chưa xác nhận phiên đăng nhập cho (?:VNDL|VNDB)\.(?: retcode=-?[0-9]{1,10})?",
            message,
        ):
            return message, None
    if type(error) is not ValueError:
        return "", None
    message = str(error)
    scoped = re.fullmatch(r"(VNDB|VNDL) / zone ([A-Z0-9]{1,12}): (.*)", message)
    if scoped:
        safe, code = _safe_wms_failure(ValueError(scoped[3]))
        if not safe and scoped[3] in SAFE_DATA_ERRORS:
            safe = scoped[3]
        return (f"{scoped[1]} / zone {scoped[2]}: {safe}", code) if safe else ("", None)
    # Only locally authored messages or strictly bounded numeric variants.
    # Never expose raw API response text, URLs or credentials.
    inventory_errors = {
        "WMS giới hạn tần suất (429). Chờ rồi tra ít zone hơn; ứng dụng không tự gọi lại liên tục.",
        "Trang WMS vượt giới hạn dung lượng.",
        "WMS trả dữ liệu nén không hợp lệ.",
        "Trang WMS giải nén vượt giới hạn dung lượng.",
        "Cấu trúc WMS không đúng data.list.",
        "WMS trả sai trang; dừng để tránh thiếu dữ liệu.",
        "WMS thay đổi kích thước trang; hãy tra cứu lại để tránh bỏ sót.",
        "WMS thiếu SKU hoặc vị trí.",
        "WMS trả dữ liệu ngoài khu vực đã chọn.",
        "Danh sách UPC không hợp lệ.",
        "Lượt tải cùng zone đang quá lâu. Hãy chọn ít zone và thử lại.",
        "Kết quả vượt giới hạn tổng dòng; chọn ít zone hơn.",
    }
    if message in inventory_errors:
        return message, 429 if "(429)" in message else None
    if re.fullmatch(r"WMS trả dữ liệu sai kho\. Kiểm tra phiên đăng nhập (?:VNDB|VNDL)\.", message):
        return message, None
    if re.fullmatch(
        r"Mất kết nối WMS ở trang [0-9]{1,7} sau một lần thử lại\. Kiểm tra mạng/VPN rồi bấm cập nhật lại\.",
        message,
    ):
        return message, None
    if re.fullmatch(
        r"WMS báo lỗi retcode=-?[0-9]{1,10}\. Kiểm tra phiên đăng nhập và quyền; dữ liệu hiện tại được giữ\.",
        message,
    ):
        return message, None
    if message in SAFE_WMS_ERRORS:
        return SAFE_WMS_ERRORS[message], None
    if message in (
        "Chưa kết nối WMS cho " + site + ". Đăng nhập WMS và kết nối kho đang chọn trong app."
        for site in ("VNDB", "VNDL")
    ):
        return SAFE_WMS_ERRORS["Mở đăng nhập WMS rồi kết nối lại."], None
    http = re.fullmatch(
        r"WMS từ chối HTTP ([1-5][0-9]{2})\. Đăng nhập hoặc chọn lại kho trong app\.",
        message,
    )
    if http:
        return "WMS từ chối yêu cầu kiểm tra phiên.", int(http[1])
    retcode = re.fullmatch(r"WMS chưa xác nhận phiên đăng nhập\. retcode=(-?[0-9]{1,10})", message)
    if retcode:
        return "WMS chưa chấp nhận phiên đăng nhập; retcode=" + retcode[1] + ".", None
    return "", None


def _safe_title(value):
    return "".join(c for c in str(value) if ord(c) >= 32 and ord(c) != 127)[:160]


def failure_detail(stage, error):
    # Never include arbitrary exception text: URLs and service responses can
    # contain authentication data. Only locally authored messages are allowed.
    hints = {
        "Phiên WMS": "Đăng nhập WMS và kết nối lại kho đang chọn trong app desktop.",
        "Đọc Google Sheets": "Kiểm tra quyền Google đã lưu và các tab kiểm kê của kho.",
        "Đọc dữ liệu bảng": "Kiểm tra Sku, Location_id, WMS Qty và các dòng có dữ liệu chưa đầy đủ.",
        "Tải đầy đủ zone WMS": "Kiểm tra phiên, mạng và giới hạn dòng WMS. Một zone lỗi sẽ dừng báo cáo; không kết luận khớp từ dữ liệu chưa đủ.",
        "Tải Onhand WMS": "Chưa tải được file Onhand đầy đủ; chưa công bố số gap.",
        "Đối chiếu": "Kiểm tra cấu trúc và kho của dữ liệu WMS.",
        "Tạo báo cáo": "Chưa tạo được báo cáo.",
    }
    wms_stage = stage in ("Phiên WMS", "Tải đầy đủ zone WMS", "Đối chiếu")
    safe_wms, wms_code = _safe_wms_failure(error) if wms_stage else ("", None)
    detail = "Lỗi tại bước: " + stage + ". " + (safe_wms or hints[stage])
    if isinstance(error, SheetSourceError):
        if error.title:
            detail += " Tab: " + _safe_title(error.title) + "."
        detail += " Chi tiết: " + error.reason
    elif type(error) is ValueError and str(error) in SAFE_DATA_ERRORS:
        detail += " Chi tiết: " + str(error)
    code = getattr(error, "code", None)
    if type(code) is not int:
        code = getattr(getattr(error, "response", None), "status_code", None)
    if type(code) is not int:
        code = wms_code
    if type(code) is int and 100 <= code <= 599:
        detail += " HTTP " + str(code) + "."
        if wms_stage and code in (401, 403):
            detail += (
                " WMS chưa cho phép đọc tồn kho với phiên hiện tại. Mở WMS, kiểm tra còn đăng nhập"
                " và có quyền kho bị lỗi; nếu trang cũng bị từ chối, đăng nhập lại hoặc kiểm tra quyền kho."
            )
    detail += (
        " Loại lỗi: "
        + type(error).__name__
        + ". Kiểm tra kết nối rồi dùng lệnh đối chiếu để thử lại."
    )
    return detail


def _reconcile_site(data_dir, max_rows, max_bytes, site, config, month, is_current=lambda: True):
    for attempt in range(2):
        stage = "Phiên WMS"
        try:
            with wms_sessions.warehouse_scope(site):
                wms_sessions.credentials(site)
                stage = "Đọc Google Sheets"
                with performance.measure(data_dir, "gap.sheet.initial." + site):
                    snapshot = read_sheets(
                        config, data_dir, max_bytes, site, compact=True, month=month
                    )
                stage = "Đọc dữ liệu bảng"
                expected, _, sources = parse_sheets(
                    snapshot, site, max_rows, allow_empty=True
                )
                zones = GAP_ZONES
                stage = "Tải Onhand WMS"
                with performance.measure(data_dir, "gap.onhand." + site):
                    rows = onhand_report.fetch(
                        data_dir,
                        site,
                        month,
                        zones,
                        max_rows,
                        cancelled=lambda: not is_current(),
                    )
                stage = "Đối chiếu"
                result = compare_skus(expected, zones, rows, site, month)
                first = snapshot_signature(expected, zones, rows, site, month)
                stage = "Đọc Google Sheets"
                with performance.measure(data_dir, "gap.sheet.verify." + site):
                    verification = read_sheets(
                        config, data_dir, max_bytes, site, compact=True, month=month
                    )
                verified_expected, _, _ = parse_sheets(
                    verification, site, max_rows, allow_empty=True
                )
                verified_zones = GAP_ZONES
                stage = "Tải Onhand WMS"
                verified_rows = rows  # The export is the fixed WMS snapshot for this check.
                stage = "Đối chiếu"
                second = snapshot_signature(
                    verified_expected, verified_zones, verified_rows, site, month
                )
                record_snapshot_check(data_dir, site, month, first, second)
                if first != second:
                    raise ValueError(
                        "Dữ liệu Sheet hoặc WMS chưa ổn định giữa hai lần đọc; chưa công bố số gap. Hãy kiểm tra lại."
                    )
            return {
                "state": "sent",
                "detail": "SeaTalk đã chấp nhận báo cáo.",
                "result": result,
                "location_results": compare(expected, zones, rows, site, month),
            }
        except Exception as error:
            failed = {
                "state": "error",
                "detail": failure_detail(stage, error),
                "result": None,
            }
            auth_error = wms_sessions.authentication_expired(error)
            if (
                attempt
                or stage
                not in ("Phiên WMS", "Tải đầy đủ zone WMS", "Tải Onhand WMS", "Đối chiếu")
                or not auth_error
                or not is_current()
            ):
                return failed
            try:
                refreshed = wms_sessions.try_refresh(site)
            except Exception:
                refreshed = False
            if not refreshed or not is_current():
                return failed
            # Restart the entire warehouse, including its Sheet and every
            # inventory page; never combine rows from two authentications.


def run_for_chat(data_dir, max_rows, max_bytes, sites=("VNDL", "VNDB")):
    """Run reconciliation synchronously and return report text for chat without SeaTalk."""
    config = settings(data_dir)
    if not config or config.get("error"):
        raise ValueError(config.get("error") or "Chưa cấu hình Google Sheet đối chiếu.")
    month = current_month()
    parts = []
    all_ok = True
    for site in sites:
        outcome = _reconcile_site(data_dir, max_rows, max_bytes, site, config, month)
        if outcome["result"] is None:
            all_ok = False
            parts.append(f"{site}: {outcome['detail']}")
            continue
        try:
            text, _ = report(
                site,
                outcome["result"],
                GAP_ZONES,
                month,
                sku_totals=True,
                location_results=outcome.get("location_results"),
            )
            parts.append(f"=== {site} ===\n{text}" if len(sites) > 1 else text)
        except Exception as error:
            all_ok = False
            parts.append(f"{site}: {failure_detail('Tạo báo cáo', error)}")
    return {"ok": all_ok, "message": "\n\n".join(parts)}


class Worker:
    """One local worker. Network uncertainty never causes an automatic resend."""

    def __init__(self, db, data_dir, max_rows, max_bytes, ready_only=False, notifier=None):
        self.notifier = notifier
        self.db, self.data_dir = db, Path(data_dir)
        self.max_rows, self.max_bytes = max_rows, max_bytes
        self.ready_only = ready_only
        self.stop_event = threading.Event()
        self._tick_lock = threading.Lock()
        with closing(sqlite3.connect(db)) as cx, cx:
            initialize(cx)
            cx.execute(
                "UPDATE reconcile_jobs SET state='cancelled',detail=? WHERE state='pending' AND origin='legacy'",
                ("Đã bỏ lịch tự động; gửi check gap để yêu cầu kiểm tra mới.",),
            )
            cx.execute(
                "UPDATE reconcile_jobs SET state='pending',phase='',detail=? WHERE state='running' AND phase='reading'",
                ("Tiếp tục kiểm tra sau khi mở lại bot; chưa gửi thông báo trước đó.",),
            )
            cx.execute(
                "UPDATE reconcile_jobs SET state='error',detail=? WHERE state='running'",
                (
                    "Bot đã dừng giữa lúc kiểm tra/gửi; không tự gửi lại. Đối chiếu thủ công để thử lại.",
                ),
            )

    def start(self):
        self.thread = threading.Thread(target=self.run, daemon=True, name="SeaTalk-check-worker")
        self.thread.start()
        return self

    def stop(self, timeout=5):
        self.stop_event.set()
        thread = getattr(self, "thread", None)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        return thread is None or not thread.is_alive()

    def current(self, owner, site, generation):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            return (
                cx.execute(
                    "SELECT 1 FROM reconcile_jobs WHERE owner=? AND site=? AND generation=? AND state='running'",
                    (owner, site, generation),
                ).fetchone()
                is not None
            )

    def tick(self, now=None):
        if not self._tick_lock.acquire(blocking=False):
            return
        try:
            return self._tick(now)
        finally:
            self._tick_lock.release()

    def _tick(self, now=None):
        config = settings(self.data_dir)
        if self.stop_event.is_set() or not config.get("enabled"):
            return
        now_ts = time.time() if now is None else now
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute("BEGIN IMMEDIATE")
            pending = cx.execute(
                "SELECT owner,site,generation FROM reconcile_jobs WHERE state='pending' AND due<=? ORDER BY due,site",
                (now_ts,),
            ).fetchall()
            first = next(
                (
                    job
                    for job in pending
                    if not self.ready_only
                    or any(
                        wms_sessions.status(job[0])[job[1]].get(key)
                        for key in ("connected", "can_switch")
                    )
                ),
                None,
            )
            if first is None:
                return
            owner = first[0]
            jobs = [
                (site, generation) for candidate, site, generation in pending if candidate == owner
            ]
            for site, generation in jobs:
                cx.execute(
                    "UPDATE reconcile_jobs SET state='running',phase='reading' WHERE owner=? AND site=? AND generation=?",
                    (owner, site, generation),
                )
        self._run_batch(owner, jobs, config)

    def _batch_current(self, owner, jobs):
        return all(self.current(owner, site, generation) for site, generation in jobs)

    def _reply_context(self, owner, site, generation):
        with closing(sqlite3.connect(self.db)) as cx:
            row = cx.execute(
                """SELECT reply_group_id,reply_thread_id FROM reconcile_jobs
                   WHERE owner=? AND site=? AND generation=? AND state='running'""",
                (owner, site, generation),
            ).fetchone()
        if row and row[0] and row[1]:
            return {"group_id": row[0], "thread_id": row[1]}
        return {}

    def _requeue_batch(self, owner, jobs):
        """A newer request replaces the whole unsent batch; wait for it together."""
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute("BEGIN IMMEDIATE")
            sites = [site for site, _ in jobs]
            due = max(
                (
                    row[0]
                    for row in cx.execute(
                        "SELECT due,site FROM reconcile_jobs WHERE owner=?", (owner,)
                    )
                    if row[1] in sites
                ),
                default=0,
            )
            for site, generation in jobs:
                cx.execute(
                    """UPDATE reconcile_jobs SET state='pending',due=?,detail='',report_file=''
                              WHERE owner=? AND site=? AND generation=? AND state='running'""",
                    (due, owner, site, generation),
                )

    def _read_site(self, owner, site, jobs, config, month):
        def current():
            return not self.stop_event.is_set() and self._batch_current(owner, jobs)

        return _reconcile_site(
            self.data_dir, self.max_rows, self.max_bytes, site, config, month, is_current=current
        )

    def _run_batch(self, owner, jobs, config):
        token = wms_sessions.request_owner.set(owner)
        outcomes, report_files = {}, {}
        superseded = False
        delivery_accepted = {}
        try:
            month = current_month()
            if len(jobs) > 1 and wms_sessions.parallel_warehouses(owner):

                def read_site(site):
                    site_token = wms_sessions.request_owner.set(owner)
                    try:
                        return self._read_site(owner, site, jobs, config, month)
                    finally:
                        wms_sessions.request_owner.reset(site_token)

                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = {site: pool.submit(read_site, site) for site, _ in jobs}
                    for site, future in futures.items():
                        outcomes[site] = future.result()
            else:
                for site, _generation in jobs:
                    if self.stop_event.is_set():
                        return
                    if not self._batch_current(owner, jobs):
                        superseded = True
                        return
                    outcomes[site] = self._read_site(owner, site, jobs, config, month)
            if not self._batch_current(owner, jobs):
                superseded = True
                return
            sites = [site for site in ("VNDL", "VNDB") if site in outcomes]
            messages = {}
            for site in sites:
                outcome = outcomes[site]
                if outcome["result"] is None:
                    messages[site] = (
                        "DEM chưa đối chiếu được " + site,
                        outcome["detail"],
                    )
                    continue
                try:
                    text, csv_data = report(
                        site,
                        outcome["result"],
                        GAP_ZONES,
                        month,
                        sku_totals=True,
                        location_results=outcome.get("location_results"),
                    )
                    report_files[site] = self._save_report(site, csv_data)
                    messages[site] = ("DEM đối chiếu " + site, text)
                except Exception as error:
                    outcome.update(
                        state="error",
                        detail=failure_detail("Tạo báo cáo", error),
                        result=None,
                    )
                    messages[site] = (
                        "DEM chưa đối chiếu được " + site,
                        outcome["detail"],
                    )
            if self.stop_event.is_set():
                return
            if not self._batch_current(owner, jobs):
                superseded = True
                return
            generations = dict(jobs)
            # Commit uncertainty before sending: only read-only work can resume.
            with closing(sqlite3.connect(self.db)) as cx, cx:
                cx.execute("BEGIN IMMEDIATE")
                for site, generation in jobs:
                    changed = cx.execute(
                        "UPDATE reconcile_jobs SET phase='delivery' WHERE owner=? AND site=? AND generation=? AND state='running'",
                        (owner, site, generation),
                    ).rowcount
                    if changed != 1:
                        cx.rollback()
                        superseded = True
                        return
            for site in sites:
                subject, text = messages[site]
                try:
                    if self.notifier:
                        accepted = self.notifier(self.data_dir, subject, text)
                    else:
                        accepted = seatalk.send_notification(
                            self.data_dir,
                            subject,
                            text,
                            **self._reply_context(owner, site, generations[site]),
                        )
                    if not accepted:
                        raise seatalk.SeaTalkError(
                            "Chưa bật cấu hình SeaTalk; chạy CAU_HINH_SEATALK_NHOM.bat."
                        )
                except Exception as error:
                    reason = (
                        str(error)
                        if isinstance(error, seatalk.SeaTalkError)
                        else "SeaTalk chưa xác nhận gửi tin."
                    )
                    outcome = outcomes[site]
                    source = outcome["detail"] + " " if outcome["state"] == "error" else ""
                    outcome.update(
                        state="error",
                        detail=source + reason + " Không tự gửi lại để tránh trùng tin.",
                    )
                else:
                    delivery_accepted[site] = True
                    if outcomes[site]["state"] == "error":
                        outcomes[site][
                            "detail"
                        ] += " SeaTalk đã chấp nhận thông báo lỗi của kho này."
        finally:
            wms_sessions.request_owner.reset(token)
            if superseded:
                self._requeue_batch(owner, jobs)
            else:
                with closing(sqlite3.connect(self.db)) as cx, cx:
                    for site, generation in jobs:
                        outcome = outcomes.get(
                            site,
                            {
                                "state": "error",
                                "detail": "Bot đã dừng trước khi kiểm tra.",
                                "result": None,
                            },
                        )
                        state, detail = outcome["state"], outcome["detail"]
                        if state == "sent" and not delivery_accepted.get(site, False):
                            state, detail = (
                                "error",
                                "Báo cáo chưa được gửi. Đối chiếu thủ công để thử lại.",
                            )
                            if self.stop_event.is_set():
                                detail = "Bot đã dừng trước khi gửi. Đối chiếu thủ công để thử lại."
                        cx.execute(
                            "UPDATE reconcile_jobs SET state=?,detail=?,report_file=? WHERE owner=? AND site=? AND generation=? AND state='running'",
                            (
                                state,
                                detail,
                                report_files.get(site, ""),
                                owner,
                                site,
                                generation,
                            ),
                        )

    def _save_report(self, site, text):
        directory = self.data_dir / "reports"
        directory.mkdir(parents=True, exist_ok=True)
        filename = site + "-" + uuid.uuid4().hex + ".csv"
        temporary = directory / (filename + ".tmp")
        temporary.write_text(text, encoding="utf-8-sig", newline="")
        temporary.replace(directory / filename)
        return filename

    def run(self):
        while not self.stop_event.wait(5):
            try:
                self.tick()
            except Exception:
                # Fixed local diagnostic; never response data or credentials.
                print("SeaTalk bot: lỗi cấu hình hoặc hàng đợi; kiểm tra trạng thái trong app.")
