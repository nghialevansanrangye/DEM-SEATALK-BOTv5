"""Select RI source rows for the Google Sheets formula workflow.

Keep all columns and source row order. Location choices are alternatives;
neither RS nor blank is required to occur in the input.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import re
import io
import zipfile
from .ri_archive import workbook_members

from .spreadsheet_io import read_xlsx
from .ri_options import column_name, is_date_filter, normalize_filter_text, validate_filters


class RiFilterError(ValueError):
    pass


def _text(value):
    return "" if value is None else str(value).strip()


@dataclass
class FilteredRi:
    headers: list
    rows: list
    source_count: int
    damage_count: int
    date_1904: bool = False

    @property
    def values(self):
        """Header plus rows for a later explicitly configured Sheet destination."""
        return [self.headers, *self.rows]


def parse_done_date(value):
    try:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{2}/[0-9]{2}/[0-9]{4}", value):
            raise ValueError()
        return datetime.strptime(value, "%d/%m/%Y").date()
    except ValueError:
        raise RiFilterError("Ngày không hợp lệ; dùng dd/mm/yyyy.") from None


def _done_day(value, date_1904=False):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value)
    if text in ("", "-"):
        return None
    # RI uses month/day/year; commands use day/month/year. Never guess
    # slash-date order, especially for ambiguous dates such as 11/12/2026.
    for pattern, fmt in (
        (r"^\d{1,2}/\d{1,2}/\d{4}(?=$|[ T])", "%m/%d/%Y"),
        (r"^\d{4}-\d{2}-\d{2}(?=$|[ T])", "%Y-%m-%d"),
    ):
        match = re.match(pattern, text)
        if match:
            try:
                return datetime.strptime(match.group(), fmt).date()
            except ValueError:
                break
    else:
        try:
            serial = Decimal(text)
            if serial.is_finite() and 0 <= serial <= 2958465:
                epoch = date(1904, 1, 1) if date_1904 else date(1899, 12, 30)
                return epoch + timedelta(days=int(serial))
        except (InvalidOperation, OverflowError):
            pass
    raise RiFilterError("Done Time có ngày không hợp lệ; chưa ghi Sheet.")


RETURN_3PL_NAMES = {
    "SPX": {"spx express"},
    "GHN": {"giao hàng nhanh", "ghn - hàng cồng kềnh"},
}


def validate_return_3pl(return_3pl, done_date):
    if return_3pl is not None and (return_3pl not in RETURN_3PL_NAMES or not done_date):
        raise RiFilterError("Lọc Return 3PL cần ngày dd/mm/yyyy và SPX hoặc GHN.")


def _column_matches(value, key, expected, date_1904):
    text = _text(value)
    if is_date_filter(key) and re.fullmatch(r"[0-9]{2}/[0-9]{2}/[0-9]{4}", expected):
        if text in ("", "-"):
            return False
        try:
            return _done_day(value, date_1904) == parse_done_date(expected)
        except RiFilterError:
            raise RiFilterError(
                f"{column_name(key)} có ngày không hợp lệ; chưa ghi Sheet."
            ) from None
    if expected in ("trong", "blank", "blanks"):
        return text in ("", "-")
    if expected in ("co", "filled"):
        return text not in ("", "-")
    return normalize_filter_text(text) == normalize_filter_text(expected)


def _filter_optional(values, site, filters, date_1904):
    try:
        validate_filters(filters)
    except ValueError as error:
        raise RiFilterError(str(error)) from None
    filters = {**filters, "quality": "damage"}
    if site not in ("VNDB", "VNDL"):
        raise RiFilterError("Kho lọc RI phải là VNDL hoặc VNDB.")
    if not isinstance(values, list) or not values or not isinstance(values[0], list):
        raise RiFilterError("File RI thiếu hàng tiêu đề.")
    headers = list(values[0])
    normalized = [" ".join(_text(v).split()).casefold() for v in headers]
    column_headers = [normalize_filter_text(h).replace("_", " ") for h in headers]
    indexes = {}
    for key in filters:
        field = column_name(key)
        matches = [i for i, h in enumerate(column_headers) if h == field]
        if len(matches) != 1:
            raise RiFilterError(f"File RI cần đúng một cột {field}; chưa lọc.")
        indexes[key] = matches[0]
    extra = [key for key in filters if key not in ("quality", "box", "loc", "done", "3pl")]
    # Evaluate ordinary predicates before date parsing, regardless of command order.
    extra.sort(key=is_date_filter)
    target = parse_done_date(filters["done"]) if "done" in filters else None
    locations = {
        f"{site}-RS-01-01-1-01" if loc == "RS" else "" if loc == "TRONG" else loc
        for loc in filters.get("loc", "").split(",")
    }
    carriers = set()
    for carrier in filters.get("3pl", "").split(","):
        carriers.update(RETURN_3PL_NAMES.get(carrier, set()))
    selected, source_count, damage_count = [], 0, 0
    for original in values[1:]:
        if not isinstance(original, list) or len(original) > len(headers):
            raise RiFilterError("Dòng dữ liệu RI không hợp lệ.")
        if not any(_text(v) for v in original):
            continue
        row = list(original) + [""] * (len(headers) - len(original))
        source_count += 1
        if (
            "sku quality" in normalized
            and _text(row[normalized.index("sku quality")]).casefold() == "damage"
        ):
            damage_count += 1
        cells = {key: _text(row[index]) for key, index in indexes.items()}
        if "quality" in cells and cells["quality"].casefold() != filters["quality"]:
            continue
        if "box" in cells:
            if filters["box"] in ("co", "trong"):
                if bool(cells["box"]) != (filters["box"] == "co"):
                    continue
            elif cells["box"].upper() not in filters["box"].split(","):
                continue
        if "loc" in cells and cells["loc"].upper() not in locations:
            continue
        if "3pl" in cells and " ".join(cells["3pl"].split()).casefold() not in carriers:
            continue
        if not all(
            _column_matches(row[indexes[key]], key, filters[key], date_1904) for key in extra
        ):
            continue
        if "done" in cells and _done_day(row[indexes["done"]], date_1904) != target:
            continue
        selected.append(row)
    return FilteredRi(headers, selected, source_count, damage_count)


def filter_rows(values, site, done_date=None, *, date_1904=False, return_3pl=None, filters=None):
    if filters is not None:
        if done_date is not None or return_3pl is not None:
            raise RiFilterError("Không trộn bộ lọc tùy chọn với tham số lọc cũ.")
        return _filter_optional(values, site, filters, date_1904)
    validate_return_3pl(return_3pl, done_date)
    target_day = parse_done_date(done_date) if done_date is not None else None
    if site not in ("VNDL", "VNDB"):
        raise RiFilterError("Kho lọc RI phải là VNDL hoặc VNDB.")
    if not isinstance(values, list) or not values or not isinstance(values[0], list):
        raise RiFilterError("File RI thiếu hàng tiêu đề.")
    headers = list(values[0])
    normalized = [" ".join(_text(value).split()).casefold() for value in headers]
    indexes = []
    for field in ("sku quality", "done time" if target_day else "location", "box id"):
        matches = [index for index, name in enumerate(normalized) if name == field]
        if len(matches) != 1:
            raise RiFilterError(f"File RI cần đúng một cột {field}; không thể lọc chắc chắn.")
        indexes.append(matches[0])
    quality_index, location_index, box_index = indexes
    carrier_index = None
    if return_3pl:
        matches = [i for i, name in enumerate(normalized) if name == "return 3pl"]
        if len(matches) != 1:
            raise RiFilterError("File RI cần đúng một cột Return 3PL; chưa lọc.")
        carrier_index = matches[0]
    allowed_location = f"{site}-RS-01-01-1-01"
    selected, source_count, damage_count = [], 0, 0
    for original in values[1:]:
        if not isinstance(original, list):
            raise RiFilterError("Dòng dữ liệu RI không hợp lệ.")
        if not any(_text(value) for value in original):
            continue
        if len(original) > len(headers):
            raise RiFilterError("Dữ liệu RI có cột ngoài hàng tiêu đề; chưa lọc.")
        # A missing trailing cell is equivalent to an empty Excel cell.
        row = list(original) + [""] * (len(headers) - len(original))
        source_count += 1
        if _text(row[quality_index]).casefold() != "damage":
            continue
        damage_count += 1
        if not _text(row[box_index]):
            continue
        if carrier_index is not None:
            carrier = " ".join(_text(row[carrier_index]).split()).casefold()
            if carrier not in RETURN_3PL_NAMES[return_3pl]:
                continue
        matches = (
            _done_day(row[location_index], date_1904) == target_day
            if target_day
            else _text(row[location_index]).upper() in ("", allowed_location)
        )
        if matches:
            selected.append(row)
    return FilteredRi(headers, selected, source_count, damage_count)


def read_filtered(
    content,
    site,
    requested_sheet=None,
    max_rows=50000,
    done_date=None,
    return_3pl=None,
    filters=None,
):
    """Read without modifying the downloaded workbook or sending data anywhere."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        members = workbook_members(archive)
        if members is not None:
            combined = None
            for member in members:
                headers, batch = [], []

                def consume(row, date_1904):
                    nonlocal combined
                    if not headers:
                        headers.extend(row)
                    else:
                        batch.append(row)
                    if len(batch) >= 1000:
                        flush(date_1904)

                def flush(date_1904):
                    nonlocal combined
                    part = filter_rows(
                        [headers, *batch],
                        site,
                        done_date,
                        date_1904=date_1904,
                        return_3pl=return_3pl,
                        filters=filters,
                    )
                    part.date_1904 = date_1904
                    if combined is None:
                        combined = part
                    else:
                        if combined.headers != part.headers or combined.date_1904 != date_1904:
                            raise RiFilterError("Các phần RI khác cấu trúc; chưa ghi Sheet.")
                        combined.rows.extend(part.rows)
                        combined.source_count += part.source_count
                        combined.damage_count += part.damage_count
                    if len(combined.rows) > max_rows:
                        raise RiFilterError(
                            "Dữ liệu RI sau lọc quá lớn; dùng khoảng thời gian ngắn hơn."
                        )
                    batch.clear()

                result = read_xlsx(
                    archive.read(member),
                    requested_sheet=requested_sheet,
                    max_rows=200001,
                    row_consumer=consume,
                )
                if requested_sheet is None and len(result["available_sheets"]) != 1:
                    raise RiFilterError("File RI có nhiều sheet; chưa ghi Sheet.")
                flush(result.get("date_1904", False))
            return combined
    result = read_xlsx(content, requested_sheet=requested_sheet, max_rows=max_rows)
    if requested_sheet is None and len(result["available_sheets"]) != 1:
        raise RiFilterError("File RI có nhiều sheet; cần chọn đúng sheet dữ liệu để lọc.")
    filtered = filter_rows(
        result["rows"],
        site,
        done_date,
        date_1904=result.get("date_1904", False),
        return_3pl=return_3pl,
        filters=filters,
    )
    filtered.date_1904 = result.get("date_1904", False)
    return filtered
