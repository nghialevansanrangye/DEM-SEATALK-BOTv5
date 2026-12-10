"""Stable RI identities and comparisons independent of export file bytes."""

import hashlib
import json
import unicodedata
from decimal import Decimal, InvalidOperation

from .ri_filter import RiFilterError


def text(value):
    return " ".join(unicodedata.normalize("NFC", "" if value is None else str(value)).split())


def columns(headers, fields):
    result = {}
    for index, header in enumerate(headers):
        name = text(header).casefold()
        if name in fields:
            if name in result:
                raise RiFilterError(f"Trùng cột {header}; chưa đối chiếu bản ghi RI.")
            result[name] = index
    return result


def cell(row, indexes, name):
    index = indexes.get(name)
    return text(row[index]) if index is not None and index < len(row) else ""


def digest(values):
    return hashlib.sha256(
        json.dumps(values, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def source_key(headers, row, site):
    site = text(site).upper()
    fields = ("return asn", "sku", "sku quality", "box id", "batch no", "uid", "whs id")
    indexes = columns(headers, fields)
    warehouse = cell(row, indexes, "whs id").upper()
    if site not in ("VNDB", "VNDL") or warehouse and warehouse != site:
        raise RiFilterError("Bản ghi RI không thuộc kho đang cập nhật.")
    values = [cell(row, indexes, name).upper() for name in fields[:-1]]
    if not all(values[:3]):
        return None
    return digest(["ri-v1", site, *values])


FIELDS = (
    "lm tracking number",
    "sku",
    "wms qty",
    "sn/order",
    "issue",
    "remark",
    "damage ratio",
    "value left (%)",
    "retail model",
    "detail reasons",
)
NUMBERS = ("wms qty", "damage ratio", "value left (%)")


def number(value, percent=False):
    if not value:
        return ""
    try:
        result = Decimal(value.rstrip("%")) / (100 if percent and value.endswith("%") else 1)
        if not result.is_finite() or result < 0 or percent and result > 1:
            raise ValueError()
    except (InvalidOperation, ValueError):
        raise RiFilterError("Số lượng hoặc tỷ lệ trong bản ghi RI/Sheet không hợp lệ.") from None
    return format(result.normalize(), "f")


def fingerprint(headers, row):
    indexes = columns(headers, FIELDS)
    values = {name: cell(row, indexes, name) for name in FIELDS if name in indexes}
    if not values.get("lm tracking number") or not values.get("sku"):
        return None
    for name in NUMBERS:
        if name in values:
            values[name] = number(values[name], percent=name != "wms qty")
    for name in ("lm tracking number", "sku", "sn/order"):
        if name in values:
            values[name] = values[name].upper()
    return digest(values)


def matching_sheet_rows(headers, rows, mapped):
    expected = fingerprint(headers, mapped)
    return [
        index
        for index, row in enumerate(rows[1:], 2)
        if expected is not None and fingerprint(headers, row) == expected
    ]


def sheet_index(headers, rows):
    """Index once per tab; avoid scanning the whole Sheet for every RI row."""
    matches: dict[str, list[int]] = {}
    for index, row in enumerate(rows[1:], 2):
        try:
            key = fingerprint(headers, row)
        except RiFilterError:
            # Historic manual/formula rows are not evidence of an exact match.
            continue
        if key is not None:
            matches.setdefault(key, []).append(index)
    return matches


def plan_import(
    source_headers, source_rows, headers, mapped, site, title, sheet_rows, last_row, known
):
    """Resolve each source identity to one existing or newly appended Sheet row.

    Destination edits are excluded from fingerprints. Quantity/quality edits are
    material changes: do not append a second copy or silently overwrite the first.
    """
    source_rows, mapped = list(source_rows), list(mapped)
    if len(source_rows) != len(mapped):
        raise RiFilterError("Số dòng nguồn RI và dữ liệu ánh xạ không khớp; chưa ghi Sheet.")
    index = sheet_index(headers, sheet_rows)
    claimed: dict[str, str] = {}
    for other_key, value in known.items():
        if value["title"] == title:
            signature = value["fingerprint"]
            if signature in claimed and claimed[signature] != other_key:
                raise RiFilterError(
                    "Hai bản ghi RI khác nhau có cùng nội dung Sheet; chưa xác định được dòng duy nhất."
                )
            claimed[signature] = other_key
    planned, seen = [], set()
    next_row = last_row + 1
    for source, target in zip(source_rows, mapped):
        key = source_key(source_headers, source, site)
        signature = fingerprint(headers, target)
        if key is None or signature is None:
            raise RiFilterError(
                "Bản ghi RI thiếu Return ASN, SKU, Sku Quality hoặc LM Tracking Number; chưa ghi Sheet để tránh trùng."
            )
        if key in seen:
            raise RiFilterError(
                "File RI có nhiều dòng cùng định danh ASN/SKU/rổ/batch; chưa ghi Sheet."
            )
        seen.add(key)
        if signature in claimed and claimed[signature] != key:
            raise RiFilterError(
                "Hai bản ghi RI khác nhau có cùng nội dung Sheet; chưa xác định được dòng duy nhất."
            )
        claimed[signature] = key
        previous = known.get(key)
        if previous and (previous["fingerprint"] != signature or previous["title"] != title):
            raise RiFilterError(
                "Bản ghi RI đã ghi trước đó nhưng số lượng hoặc nội dung đã đổi; cần đối chiếu Sheet, không thêm trùng."
            )
        matches = index.get(signature, [])
        if len(matches) > 1:
            raise RiFilterError(
                "Có nhiều dòng Sheet khớp cùng bản ghi RI; cần xử lý dòng trùng trước khi cập nhật."
            )
        if previous and not matches:
            raise RiFilterError(
                "Bản ghi RI đã ghi nhưng không còn khớp Sheet; kiểm tra chỉnh sửa trước khi cập nhật."
            )
        row_number = matches[0] if matches else next_row
        if not matches:
            next_row += 1
        record = dict(source_key=key, fingerprint=signature, title=title, row=row_number)
        planned.append((source, target, record, not matches))
    return planned
