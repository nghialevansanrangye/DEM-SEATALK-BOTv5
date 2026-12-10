"""Map filtered RI records to the confirmed Damage After sheet columns."""

from decimal import Decimal, InvalidOperation
from datetime import date, datetime, timezone, timedelta
import re

from .ri_filter import RiFilterError

SOURCE_COLUMNS = {
    "SN/ORDER": "Original Order SN",
    "Detail reasons": "Damage Type",
    "Issue": "QC Remark",
    "Remark": "QC Remark",
    "Retail Model": "Purchase Type",
    "SOP": "Follow Up Remark",
    "LM Tracking Number": "LM Tracking Number",
    "WH": "WHS ID",
    "Sku": "SKU",
    "Name": "SKU Name",
    "WMS Qty": "Received Qty",
    "Actual Qty": "Received Qty",
    "IB price": "Sku Price",
    "Rank": "Damage Degree",
    "Supplier ID": "Supplier ID",
    "Supplier Name": "Supplier Name",
    "Shop id": "Shop ID",
    "Reinbound type": "Inbound Type",
}


def _key(value):
    return " ".join(str(value).split()).casefold()


def issue_type(issue):
    text = "" if issue is None else str(issue).strip()
    match = re.search(r"(?<![\d.,])\d+(?:[.,]\d+)?\s*%", text)
    return text[: match.start()].strip() if match else ""


def _ratio(value):
    """RI percentages have a percent sign; bare numeric ratios use 0..1."""
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    try:
        ratio = Decimal(text.rstrip("%")) / (100 if text.endswith("%") else 1)
    except InvalidOperation:
        raise RiFilterError("Damage Percentage không phải phần trăm hợp lệ.") from None
    if not ratio.is_finite() or not 0 <= ratio <= 1:
        raise RiFilterError("Damage Percentage phải nằm trong khoảng 0% đến 100%.")
    return ratio


def map_to_sheet(filtered, target_headers, site="VNDB"):
    """Return values only; unknown columns stay blank. Does not write to Sheets.

    Percentage outputs are numeric fractions for percent-formatted Sheet cells.
    Callers must preserve existing formula cells when choosing a write range.
    """
    now = datetime.now(timezone(timedelta(hours=7)))
    quarter = f"Q{(now.month - 1) // 3 + 1}.{now.year}"
    fixed = {
        "reasons": "Damage from RR/FD source",
        "date": (now.date() - date(1899, 12, 30)).days,
        "quarter": quarter,
        "quater": quarter,
        "before/ after ob": "After Outbound",
        "investigating/ confirmed dem": "Confirmed DEM",
        "dem type": "Damaged",
        "thanh lý/ đền bù": {"VNDL": "Đền bù", "VNDB": "Thanh lí"}[site],
    }
    indexes = {}
    for index, header in enumerate(filtered.headers):
        key = _key(header)
        if key in indexes and key:
            raise RiFilterError("File RI có tiêu đề cột trùng; chưa ánh xạ dữ liệu.")
        indexes[key] = index
    sources = {_key(target): _key(source) for target, source in SOURCE_COLUMNS.items()}
    result = []
    for row in filtered.rows:

        def get(name):
            index = indexes.get(_key(name))
            value = row[index] if index is not None and index < len(row) else ""
            return "" if value is None or (isinstance(value, str) and not value.strip()) else value

        ratio = _ratio(get("Damage Percentage"))
        output = []
        for header in target_headers:
            key = _key(header)
            # Both Date columns use today's Vietnam date as a real Sheets date.
            if key in fixed:
                value = fixed[key]
            elif key == "type":
                value = issue_type(get("QC Remark"))
            elif key == "damage ratio":
                value = "" if ratio is None else float(ratio)
            elif key == "value left (%)":
                value = "" if ratio is None else float(Decimal(1) - ratio)
            else:
                value = get(sources[key]) if key in sources else ""
            output.append(value)
        result.append(output)
    return result
