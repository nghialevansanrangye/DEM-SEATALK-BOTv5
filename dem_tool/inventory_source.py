"""On-demand SKU catalog with preferred NRP locations."""

import re
from . import wms_search


def priority(item):
    location = item["location"].upper()
    if re.fullmatch(r"(VNDL|VNDB)-NRP-01-01-[123]-0[1-4]", location):
        rank = 0
    elif re.fullmatch(r"(VNDL|VNDB)-NRP-01-01-1-10", location):
        rank = 1
    else:
        rank = 2
    return rank, location


def fetch(site, max_rows, max_bytes, sku=""):
    """Fetch one SKU/UPC only; never expand into a warehouse-wide zone scan."""
    if not sku or not re.fullmatch(r"[0-9]+(?:_[0-9]+)?", sku):
        raise ValueError("Quét hoặc nhập SKU/UPC để lấy dữ liệu WMS theo mã.")
    snapshot = wms_search.search(site, [], max_rows, max_bytes, sku_upc_code=sku, page_size=100)
    total = snapshot["scanned_records"]
    options = {}
    for item in snapshot["rows"]:
        options.setdefault(item["sku"], []).append(item)
    rows = []
    for sku, locations in options.items():
        locations.sort(key=priority)
        first = locations[0]
        row = [""] * 31
        codes = list(dict.fromkeys(code for item in locations for code in item.get("barcodes", [])))
        row[0], row[1], row[5], row[12], row[30] = (
            sku,
            first["name"],
            str(first["quantity"]),
            first["location"],
            ",".join(codes),
        )
        rows.append(row)
    return {
        "rows": rows,
        "location_options": options,
        "source": "WMS",
        "zone": "Theo SKU",
        "count": len(rows),
        "record_count": total,
        "pages": snapshot["pages"],
    }
