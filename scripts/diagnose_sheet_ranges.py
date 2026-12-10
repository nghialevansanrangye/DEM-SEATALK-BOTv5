"""Read-only range diagnostics; never print tokens or inventory values."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot import sheet_source as source
from urllib.parse import unquote

original = source._json_response


def traced(session, url, params, budget, title=None):
    try:
        result = original(session, url, params, budget, title)
    except source.SheetSourceError as error:
        print(
            "FAILED",
            title,
            error.code,
            params.get("ranges"),
            unquote(url.split("/values/")[-1]) if "/values/" in url else "batch/metadata",
        )
        raise
    if title is None:
        for entry in result.get("sheets", []):
            prop = entry.get("properties", {})
            if prop.get("title") in ("Onhand VNDL", "Onhand VNDB"):
                print("GRID", prop["title"], prop.get("gridProperties"))
    return result


source._json_response = traced
for site in ("VNDL", "VNDB"):
    try:
        snapshot = source.read_sheets(
            {"private_sheet": True}, "data", 100 * 1024 * 1024, site, compact=True, month=12
        )
        print(site, "OK", sum(len(tab.rows) for tab in snapshot.tabs))
    except source.SheetSourceError as error:
        print(site, "ERROR", error.code, error.reason)
