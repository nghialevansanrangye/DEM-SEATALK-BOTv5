"""Carrier rule for the Damage After Cell list lookup."""

import re
import unicodedata
from datetime import datetime, timezone, timedelta
from decimal import Decimal

from .ri_filter import RiFilterError
from .ri_sheet_mapping import _ratio


def current_month():
    return datetime.now(timezone(timedelta(hours=7))).month


def missing_location(cell_rows, site, month=None):
    month = current_month() if month is None else month
    if site == "VNDL":
        # VNDL missing stock uses the monthly IMBC location, not a Cell list cell.
        if type(month) is not int or not 1 <= month <= 12:
            raise RiFilterError("Tháng của loc mất xác không hợp lệ; chưa ghi Sheet.")
        return f"VNDL-IMBC-01-01-{month}-01"
    pattern = re.compile(re.escape(site) + r"-IMBC-[A-Z0-9_]+-[A-Z0-9_]+-(\d{1,2})-[A-Z0-9_]+")
    matches = set()
    for row in cell_rows:
        for value in row:
            loc = str(value).strip().upper()
            match = pattern.fullmatch(loc)
            if match and int(match[1]) == month:
                matches.add(loc)
    if len(matches) != 1:
        raise RiFilterError(
            f"Cell list {site}: cần đúng một loc IMBC tháng {month}, tìm thấy {len(matches)}; chưa ghi Sheet."
        )
    return matches.pop()


def resolve_location(cell_rows, site, carrier, purchase_type, damage, month):
    """Look up P:U (Location, Pathway, Segment, Floor, Column, note)."""
    group = carrier_group(carrier)
    ratio = _ratio(damage)
    if not group or ratio is None:
        return ""
    matches = set()
    for row in cell_rows:
        if len(row) < 4:
            continue
        location, pathway, segment, floor = [str(v).strip() for v in row[:4]]
        if not location.upper().startswith(f"{site}-{group}-"):
            continue
        month_match = re.fullmatch(r"(?:tháng\s*|t\s*)?(\d{1,2})", floor.casefold())
        if not month_match or int(month_match[1]) != month:
            continue
        rule = pathway.replace(" ", "").replace("≥", ">=").casefold()
        if not (
            (rule == ">=70%damage" and ratio >= Decimal("0.7"))
            or (rule == "<70%damage" and ratio < Decimal("0.7"))
        ):
            continue
        from .reconcile_bot import location as parse_location

        try:
            normalized, loc_site, loc_zone, loc_month = parse_location(location)
        except ValueError:
            raise RiFilterError("Cell list có Location không hợp lệ; chưa ghi Sheet.") from None
        if (loc_site, loc_zone, loc_month) != (site, group, month):
            raise RiFilterError(
                "Tháng trong Location không khớp tháng Cell list; sửa Cell list trước khi ghi Sheet."
            )
        location = normalized
        matches.add(location)
    if len(matches) > 1:
        raise RiFilterError(
            "Cell list có nhiều Location cùng điều kiện trong tháng hiện tại; chưa ghi Sheet."
        )
    return next(iter(matches), "")


def apply_locations(filtered, headers, mapped, cell_rows, site, month=None):
    if "Location_id" not in headers:
        return
    indexes = {str(v).strip().casefold(): i for i, v in enumerate(filtered.headers)}

    def value(row, name):
        index = indexes.get(name.casefold())
        return row[index] if index is not None and index < len(row) else ""

    month = current_month() if month is None else month
    target = headers.index("Location_id")
    for source, output in zip(filtered.rows, mapped):
        output[target] = resolve_location(
            cell_rows,
            site,
            value(source, "Return 3PL"),
            value(source, "Purchase Type"),
            value(source, "Damage Percentage"),
            month,
        )


def carrier_group(carrier):
    """Return only an unambiguous SPX/GHN group; do not infer from price."""
    text = "".join(
        c
        for c in unicodedata.normalize("NFD", str(carrier or "").upper())
        if unicodedata.category(c) != "Mn"
    )
    tokens = set(re.findall(r"[A-Z0-9]+", text))
    matches = tokens & {"SPX", "GHN"}
    if re.search(r"\bGIAO\s+HANG\s+NHANH\b", text):
        matches.add("GHN")
    if matches == {"SPX"}:
        return "DBC"
    if matches == {"GHN"}:
        return "DRT"
    return ""
