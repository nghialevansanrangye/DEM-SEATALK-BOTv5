"""Read location rules and source fields; no Sheet or WMS writes."""

from pathlib import Path
import sys
import json
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot import ri_sheet  # noqa: E402 -- project path bootstrap above
from dem_bot.ri_filter import read_filtered  # noqa: E402 -- project path bootstrap above
from dem_bot.ri_location import (  # noqa: E402 -- project path bootstrap above
    resolve_location,
    current_month,
)

with ri_sheet.open_session(ROOT / "data") as session:
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + ri_sheet.configured_sheet_id(
        ROOT / "data"
    )
    rows = ri_sheet._get(
        session,
        base + "/values/" + quote("'VNDB - Cell list.26'!P:U", safe=""),
        valueRenderOption="FORMATTED_VALUE",
    ).get("values", [])
files = sorted(
    (ROOT / "data" / "ri-reports").glob("*/*"), key=lambda p: p.stat().st_mtime, reverse=True
)
for path in files:
    if path.suffix not in (".xlsx", ".zip") or "VNDB" not in path.name:
        continue
    filtered = read_filtered(path.read_bytes(), "VNDB")
    for row in filtered.rows:
        values = dict(zip(filtered.headers, row))
        if str(values.get("Box ID", "")).upper() == "RIB00302":
            result = {
                h: v
                for h, v in values.items()
                if h.lower()
                in ("sku id", "sku", "return 3pl", "purchase type", "damage percentage")
            }
            result["resolved_location"] = resolve_location(
                rows,
                "VNDB",
                values.get("Return 3PL"),
                values.get("Purchase Type"),
                values.get("Damage Percentage"),
                current_month(),
            )
            print(json.dumps(result, ensure_ascii=True))
    break
