"""Read only RI headers and the two recorded imports; never modify the Sheet."""

import json
from pathlib import Path
import sys
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot import ri_sheet  # noqa: E402
from dem_bot.spreadsheet_io import read_xlsx  # noqa: E402


def main():
    data_dir = ROOT / "data"
    reports = sorted(
        (data_dir / "ri-reports").rglob("*VNDB_RI_ORDER_REPORT.xlsx"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if reports:
        headers = []

        def capture(row, date_1904):
            if not headers:
                headers.extend(row)

        read_xlsx(reports[0].read_bytes(), max_rows=200001, row_consumer=capture)
        print("RI_HEADERS", json.dumps(headers, ensure_ascii=True))
    if "--sheet" not in sys.argv:
        return
    title = ri_sheet.TABS["VNDB"][1]
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + ri_sheet.configured_sheet_id(data_dir)
    with ri_sheet.open_session(data_dir) as session:

        def read(area):
            return ri_sheet._get(
                session,
                base + "/values/" + quote(area, safe=""),
                valueRenderOption="UNFORMATTED_VALUE",
            ).get("values", [])

        headers = read("'" + title + "'!A1:AV1")[0]
        rows = read("'" + title + "'!A177:AV184")
        fields = (
            "LM Tracking Number",
            "Sku",
            "WMS Qty",
            "Actual Qty",
            "SN/ORDER",
            "Issue",
            "Damage ratio",
            "Location_id",
        )
        for index, row in enumerate(rows, 177):
            values = {
                key: row[headers.index(key)]
                for key in fields
                if key in headers and headers.index(key) < len(row)
            }
            print("SHEET_ROW", index, json.dumps(values, ensure_ascii=True))


if __name__ == "__main__":
    main()
