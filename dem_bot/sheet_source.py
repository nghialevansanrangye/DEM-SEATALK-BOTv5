"""Read all inventory tabs for one warehouse without returning partial snapshots."""

from dataclasses import dataclass
import io
import json
from pathlib import Path
import re
import os
import tempfile
import unicodedata
from urllib.parse import quote
from urllib.request import urlopen
import zipfile

from .config import SITES, positive_int
from .spreadsheet_io import read_xlsx, xlsx_sheet_names

from .source_settings import sheet_id as configured_sheet_id

EXCLUDED_GAP_SHEET_IDS = frozenset({610641015, 1477393123})
SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
MAX_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
MAX_ZIP_ENTRIES = 5000


@dataclass(frozen=True)
class SheetTab:
    title: str
    rows: list


@dataclass(frozen=True)
class SheetSnapshot:
    tabs: tuple[SheetTab, ...]
    skipped: tuple[str, ...] = ()


class SheetSourceError(ValueError):
    """Safe diagnostics: reasons are authored locally, never remote response text."""

    def __init__(self, reason: str, title: str | None = None):
        self.reason = reason
        self.title = title
        self.code: int | None = None
        self.setup_site: str | None = None
        super().__init__(reason)


class _Budget:
    def __init__(self, limit):
        if type(limit) is not int or limit <= 0:
            raise ValueError("Giới hạn dung lượng Sheet phải là số nguyên dương.")
        self.limit = limit
        self.used = 0

    def charge(self, count, title=None):
        self.used += count
        if self.used > self.limit:
            raise SheetSourceError("Tổng dữ liệu các tab vượt giới hạn dung lượng.", title)


def _normalized_title(title):
    return "".join(
        c
        for c in unicodedata.normalize("NFD", title.upper()).replace("Đ", "D")
        if not unicodedata.combining(c)
    )


def _select_titles(titles, site, excluded_titles=()):
    if site not in SITES:
        raise SheetSourceError("Kho đối chiếu không hợp lệ.")
    warehouse = re.compile(r"(?<![A-Z0-9])" + re.escape(site) + r"(?![A-Z0-9])")
    selected, skipped, seen = [], [], set()
    for title in titles:
        if not isinstance(title, str):
            raise SheetSourceError("Danh sách tab Google Sheets không hợp lệ.")
        normalized = _normalized_title(title)
        if not warehouse.search(normalized):
            continue
        compact = re.sub(r"[^A-Z0-9]", "", normalized)
        # These are configuration/reference tabs, not counted inventory. Other
        # warehouse tabs are returned even if their layout is invalid: the
        # caller must report an error instead of silently dropping their data.
        if (
            title in excluded_titles
            or "MISSINGAFTER" in compact
            or re.search(r"(?<![A-Z0-9])IMBC(?![A-Z0-9])", normalized)
            or any(word in compact for word in ("CELLLIST", "MAPPING", "CONFIG", "CAUHINH"))
        ):
            skipped.append(title)
            continue
        key = title.casefold()
        if key in seen:
            raise SheetSourceError("Có tên tab trùng, không thể đọc dữ liệu duy nhất.", title)
        seen.add(key)
        selected.append(title)
    if not selected:
        raise SheetSourceError("Không tìm thấy tab dữ liệu kiểm kê của kho đang chọn.")
    return selected, skipped


def _read_response(response, budget, title=None):
    body = bytearray()
    if hasattr(response, "iter_content"):
        chunks = response.iter_content(65536)
    else:
        chunks = iter(lambda: response.read(65536), b"")
    for chunk in chunks:
        if not chunk:
            continue
        budget.charge(len(chunk), title)
        body.extend(chunk)
    return bytes(body)


def _safe_failure(reason, title, error):
    if isinstance(error, SheetSourceError):
        if error.title is None:
            error.title = title
        return error
    safe = SheetSourceError(reason, title)
    code = getattr(error, "code", None)
    if type(code) is not int:
        code = getattr(getattr(error, "response", None), "status_code", None)
    if type(code) is int and 100 <= code <= 599:
        safe.code = code
    return safe


def _json_response(session, url, params, budget, title=None):
    try:
        with session.get(url, params=params, timeout=30, stream=True) as response:
            response.raise_for_status()
            return json.loads(_read_response(response, budget, title))
    except Exception as error:
        raise _safe_failure("Không tải được dữ liệu Google Sheets.", title, error) from None


def _validate_rows(rows, title, remaining):
    if not isinstance(rows, list) or any(not isinstance(row, list) for row in rows):
        raise SheetSourceError("Cấu trúc dòng dữ liệu trong tab không hợp lệ.", title)
    if len(rows) > remaining:
        raise SheetSourceError("Tổng số dòng các tab vượt giới hạn.", title)
    return rows


def _inventory_values(session, base, quoted_title, budget, title, month=None, row_count=None):
    # Reconciliation needs only identifiers and quantity, not names/images/formulas.
    from .reconcile_bot import header

    aliases = (
        {"SKUID", "SKU"},
        {"LOCATION", "LOCATIONID", "LOC"},
        {"WMSQTY", "ONHANDQTY", "ONHANDQUANTITY", "QUANTITY", "QTY", "SOLUONG"},
    )
    preview_end = min(20, row_count) if row_count is not None else 20
    preview = _json_response(
        session,
        base + "/values/" + quote(quoted_title + f"!1:{preview_end}", safe=""),
        {"valueRenderOption": "FORMATTED_VALUE"},
        budget,
        title,
    )
    for offset, row in enumerate(preview.get("values", [])):
        headers = list(map(header, row))
        if not all(set(headers) & group for group in aliases):
            continue
        indexes = [next(i for i, h in enumerate(headers) if h in group) for group in aliases]
        if "WMSQTY" in headers:
            indexes[2] = headers.index("WMSQTY")
        if row_count is not None and offset + 2 > row_count:
            return {"values": [["Sku", "Location_id", "WMS Qty"]]}

        def column(index):
            result = ""
            while index >= 0:
                index, digit = divmod(index, 26)
                result = chr(65 + digit) + result
                index -= 1
            return result

        ranges = [f"{quoted_title}!{column(i)}{offset + 2}:{column(i)}" for i in indexes]
        if month is not None:
            return _monthly_inventory_values(
                session,
                base,
                quoted_title,
                budget,
                title,
                ranges,
                column(indexes[2]),
                offset + 2,
                month,
                row_count=row_count,
            )
        result = _json_response(
            session,
            base + "/values:batchGet",
            {"ranges": ranges, "valueRenderOption": "FORMATTED_VALUE", "majorDimension": "COLUMNS"},
            budget,
            title,
        )
        values = result.get("valueRanges", [])
        if len(values) != 3:
            raise SheetSourceError("Google chưa trả đủ các cột đối chiếu.", title)
        columns = [(entry.get("values") or [[]])[0] for entry in values]
        size = max(map(len, columns))
        return {
            "values": [["Sku", "Location_id", "WMS Qty"]]
            + [[col[i] if i < len(col) else "" for col in columns] for i in range(size)]
        }
    # Preserve support for unusual templates with a header below row 20.
    return _json_response(
        session,
        base + "/values/" + quote(quoted_title, safe=""),
        {"valueRenderOption": "FORMATTED_VALUE"},
        budget,
        title,
    )


def _monthly_inventory_values(
    session, base, quoted_title, budget, title, ranges, qty_column, first_row, month, row_count=None
):
    """Read identifiers to find current-month rows, then only their quantities.

    Missing/invalid locations stay in the result for normal validation. Never
    guess a month from tab names or cache row offsets across checks.
    """
    from .reconcile_bot import location

    def read_columns(requested):
        result = _json_response(
            session,
            base + "/values:batchGet",
            {
                "ranges": requested,
                "valueRenderOption": "FORMATTED_VALUE",
                "majorDimension": "COLUMNS",
            },
            budget,
            title,
        )
        entries = result.get("valueRanges")
        if not isinstance(entries, list) or len(entries) != len(requested):
            raise SheetSourceError("Google chưa trả đủ các vùng đối chiếu.", title)
        columns = []
        for entry in entries:
            values = entry.get("values", []) if isinstance(entry, dict) else None
            if (
                not isinstance(values, list)
                or len(values) > 1
                or values
                and not isinstance(values[0], list)
            ):
                raise SheetSourceError("Cấu trúc cột đối chiếu không hợp lệ.", title)
            columns.append(values[0] if values else [])
        return columns

    skus, locations = read_columns(ranges[:2])
    size = max(len(skus), len(locations))
    # Detect quantity-only trailing rows rather than silently losing inventory
    # whose identifiers are absent. Interior gaps are retained below as well.
    tail = (
        read_columns([f"{quoted_title}!{qty_column}{first_row + size}:{qty_column}"])[0]
        if row_count is None or first_row + size <= row_count
        else []
    )
    if any(str(value).strip() for value in tail):
        raise SheetSourceError("Có số lượng thiếu SKU/Location ở cuối bảng; kiểm tra Sheet.", title)
    selected = []
    for i in range(size):
        sku = skus[i] if i < len(skus) else ""
        loc = locations[i] if i < len(locations) else ""
        try:
            if location(loc)[3] != month:
                continue
        except ValueError:
            pass
        selected.append((i, sku, loc))
    spans: list[list[int]] = []
    for i, _, _ in selected:
        if spans and i == spans[-1][1] + 1:
            spans[-1][1] = i
        else:
            spans.append([i, i])
    quantities: dict[int, object] = {}
    for start in range(0, len(spans), 100):
        batch = spans[start : start + 100]
        requested = [
            f"{quoted_title}!{qty_column}{first_row + a}:{qty_column}{first_row + b}"
            for a, b in batch
        ]
        for (a, b), values in zip(batch, read_columns(requested)):
            if len(values) > b - a + 1:
                raise SheetSourceError("Google trả dữ liệu vượt vùng đã yêu cầu.", title)
            quantities.update((a + i, value) for i, value in enumerate(values))
    return {
        "values": [["Sku", "Location_id", "WMS Qty"]]
        + [[sku, loc, quantities.get(i, "")] for i, sku, loc in selected]
    }


def _month_rows(rows, month):
    if month is None:
        return rows
    from .reconcile_bot import header, location

    for start, row in enumerate(rows):
        headers = list(map(header, row))
        indexes = [i for i, name in enumerate(headers) if name in {"LOCATION", "LOCATIONID", "LOC"}]
        if not indexes:
            continue
        index = indexes[0]
        selected = rows[: start + 1]
        for record in rows[start + 1 :]:
            try:
                record_month = location(record[index])[3]
            except (ValueError, IndexError):
                # Keep malformed rows for normal validation; never hide unknown inventory.
                selected.append(record)
                continue
            if record_month == month:
                selected.append(record)
        return selected
    return rows


def _read_private(data_dir, budget, site, compact=False, month=None, *, access_only=False):
    sheet_id = configured_sheet_id(data_dir)
    token = Path(data_dir) / "google-sheet-token.json"
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import AuthorizedSession

        budget.charge(token.stat().st_size)
        credentials = Credentials.from_authorized_user_file(str(token), scopes=SCOPES)
    except Exception as error:
        raise _safe_failure(
            "Chưa đọc được quyền Google đã lưu; cấp quyền đọc Sheet lại.", None, error
        ) from None
    with AuthorizedSession(credentials) as session:
        base = "https://sheets.googleapis.com/v4/spreadsheets/" + sheet_id
        metadata = _json_response(session, base, {"fields": "sheets.properties"}, budget)
        try:
            titles = [entry["properties"]["title"] for entry in metadata["sheets"]]
            excluded_titles = {
                entry["properties"]["title"]
                for entry in metadata["sheets"]
                if entry["properties"].get("sheetId") in EXCLUDED_GAP_SHEET_IDS
            }
        except (KeyError, TypeError):
            raise SheetSourceError("Danh sách tab Google Sheets không hợp lệ.") from None
        selected, skipped = _select_titles(titles, site, excluded_titles)
        remaining = (
            len(selected) if access_only else positive_int("DEM_MAX_ROWS", 50000) + len(selected)
        )
        tabs = []
        for title in selected:
            quoted_title = "'" + title.replace("'", "''") + "'"
            properties = next(
                entry["properties"]
                for entry in metadata["sheets"]
                if entry["properties"]["title"] == title
            )
            row_count = properties.get("gridProperties", {}).get("rowCount")
            if row_count is not None and (type(row_count) is not int or row_count < 1):
                raise SheetSourceError("Giới hạn dòng của tab không hợp lệ.", title)
            if access_only:
                # Setup proves values access, not inventory correctness. Even a
                # blank A1 is valid; never download a whole tab to test login.
                values = _json_response(
                    session,
                    base + "/values/" + quote(quoted_title + "!A1", safe=""),
                    {"valueRenderOption": "FORMATTED_VALUE"},
                    budget,
                    title,
                )
            else:
                values = (
                    _inventory_values(
                        session, base, quoted_title, budget, title, month=month, row_count=row_count
                    )
                    if compact
                    else _json_response(
                        session,
                        base + "/values/" + quote(quoted_title, safe=""),
                        {"valueRenderOption": "FORMATTED_VALUE"},
                        budget,
                        title,
                    )
                )
            if not isinstance(values, dict):
                raise SheetSourceError("Cấu trúc dữ liệu trong tab không hợp lệ.", title)
            rows = values.get("values", [])
            if not isinstance(rows, list) or any(not isinstance(row, list) for row in rows):
                raise SheetSourceError("Cấu trúc dòng dữ liệu trong tab không hợp lệ.", title)
            rows = _validate_rows(_month_rows(rows, month), title, remaining)
            if access_only and (len(rows) > 1 or any(len(row) > 1 for row in rows)):
                raise SheetSourceError("Google trả dữ liệu vượt vùng đã yêu cầu.", title)
            remaining -= len(rows)
            tabs.append(SheetTab(title, rows))
        try:
            # Refresh-token changes remain private to the local data directory.
            contents = credentials.to_json()
            budget.charge(len(contents.encode("utf-8")))
            handle, name = tempfile.mkstemp(dir=token.parent, prefix=".google-sheet-")
            temporary = Path(name)
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    stream.write(contents)
                temporary.replace(token)
            finally:
                temporary.unlink(missing_ok=True)
        except Exception as error:
            raise _safe_failure(
                "Không lưu được quyền Google sau khi đọc Sheet.", None, error
            ) from None
    return SheetSnapshot(tuple(tabs), tuple(skipped))


def verify_sheet_access(config, data_dir, max_bytes, site="VNDL"):
    """Verify setup access without returning a partial inventory snapshot.

    Private Sheets use metadata plus one cell per selected inventory tab.
    Public workbook setup retains its existing bounded export validation.
    Reconciliation must continue to use read_sheets for actual inventory.
    """
    if site not in SITES:
        raise SheetSourceError("Kho đối chiếu không hợp lệ.")
    if not config.get("private_sheet"):
        read_sheets(config, data_dir, max_bytes, site)
        return
    try:
        _read_private(data_dir, _Budget(max_bytes), site, access_only=True)
    except Exception as error:
        raise _safe_failure("Không hoàn tất đọc Google Sheets.", None, error) from None


def _read_public(budget, site, sheet_id):
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=xlsx"
    try:
        with urlopen(url, timeout=30) as response:
            body = _read_response(response, budget)
    except Exception as error:
        raise _safe_failure(
            "Không tải được workbook công khai; cần cấp quyền đọc Google.", None, error
        ) from None
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            entries = archive.infolist()
            if (
                len(entries) > MAX_ZIP_ENTRIES
                or sum(info.file_size for info in entries) > MAX_UNCOMPRESSED_BYTES
            ):
                raise SheetSourceError("Workbook Excel giải nén vượt giới hạn an toàn.")
            names = [name for name, _ in xlsx_sheet_names(archive)]
        selected, skipped = _select_titles(names, site)
        remaining = positive_int("DEM_MAX_ROWS", 50000) + len(selected)
        tabs = []
        for title in selected:
            try:
                result = read_xlsx(body, requested_sheet=title, max_rows=remaining)
                if result["sheet"] != title:
                    raise SheetSourceError("Tên tab được đọc không khớp tab đã chọn.", title)
                rows = _validate_rows(result["rows"], title, remaining)
                remaining -= len(rows)
                tabs.append(SheetTab(title, rows))
            except Exception as error:
                raise _safe_failure(
                    "Không đọc được tab trong workbook Excel.", title, error
                ) from None
        return SheetSnapshot(tuple(tabs), tuple(skipped))
    except Exception as error:
        raise _safe_failure(
            "Không đọc được workbook XLSX; cần cấp quyền đọc Google.", None, error
        ) from None


def read_sheets(config, data_dir, max_bytes, site="VNDL", *, compact=False, month=None):
    """Read every inventory tab for the warehouse, or fail the whole snapshot.

    Hidden inventory tabs remain included. IMBC and Cell List/configuration tabs are
    explicitly listed in skipped. Header and quantity validation belongs to the
    reconciliation layer, which sees each tab's title and independent layout.
    """
    if site not in SITES:
        raise SheetSourceError("Kho đối chiếu không hợp lệ.")
    if month is not None and (type(month) is not int or not 1 <= month <= 12):
        raise SheetSourceError("Tháng đối chiếu phải từ 1 đến 12.")
    budget = _Budget(max_bytes)
    if config.get("private_sheet"):
        try:
            return _read_private(data_dir, budget, site, compact=compact, month=month)
        except Exception as error:
            raise _safe_failure("Không hoàn tất đọc Google Sheets.", None, error) from None
    snapshot = _read_public(budget, site, configured_sheet_id(data_dir))
    return SheetSnapshot(
        tuple(SheetTab(tab.title, _month_rows(tab.rows, month)) for tab in snapshot.tabs),
        snapshot.skipped,
    )
