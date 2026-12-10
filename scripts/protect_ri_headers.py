"""Inspect or protect bot-owned RI header rows without changing cell values."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot.ri_sheet import open_session, TABS, MISSING_TABS
from dem_bot.source_settings import sheet_id as configured_sheet_id


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + configured_sheet_id(
        Path(__file__).resolve().parents[1] / "data"
    )
    wanted = dict(list(TABS.values()) + list(MISSING_TABS.values()))
    with open_session(Path(__file__).resolve().parents[1] / "data") as session:
        response = session.get(
            base, params={"fields": "sheets(properties,protectedRanges)"}, timeout=30
        )
        response.raise_for_status()
        sheets = {s["properties"]["sheetId"]: s for s in response.json()["sheets"]}
        requests = []
        for sid, title in wanted.items():
            sheet = sheets[sid]
            if sheet["properties"]["title"] != title:
                raise RuntimeError("Tên tab không khớp: " + title)
            response = session.get(base + "/values/" + "'" + title + "'!1:1", timeout=30)
            response.raise_for_status()
            headers = response.json().get("values", [[]])[0]
            for required in ("Sku", "WMS Qty", "Location_id", "SN/ORDER"):
                if headers.count(required) != 1:
                    raise RuntimeError(title + ": tiêu đề không hợp lệ: " + required)
            description = "DEM BOT: bảo vệ tiêu đề RI — không đổi tên/xóa/chèn cột"
            existing = [
                p for p in sheet.get("protectedRanges", []) if p.get("description") == description
            ]
            protection = {
                "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1},
                "description": description,
                "warningOnly": False,
                "editors": {"users": [], "groups": [], "domainUsersCanEdit": False},
            }
            if existing:
                protection["protectedRangeId"] = existing[0]["protectedRangeId"]
                requests.append(
                    {
                        "updateProtectedRange": {
                            "protectedRange": protection,
                            "fields": "range,description,warningOnly,editors",
                        }
                    }
                )
            else:
                requests.append({"addProtectedRange": {"protectedRange": protection}})
            print(
                json.dumps(
                    {"tab": title, "columns": len(headers), "existing": len(existing)},
                    ensure_ascii=False,
                )
            )
        if args.apply:
            response = session.post(base + ":batchUpdate", json={"requests": requests}, timeout=30)
            response.raise_for_status()
            response = session.get(
                base,
                params={"fields": "sheets(properties(sheetId,title),protectedRanges)"},
                timeout=30,
            )
            response.raise_for_status()
            for sheet in response.json()["sheets"]:
                if sheet["properties"]["sheetId"] not in wanted:
                    continue
                matches = [
                    p
                    for p in sheet.get("protectedRanges", [])
                    if p.get("description", "").startswith("DEM BOT: bảo vệ tiêu đề RI")
                ]
                assert matches and not matches[0].get("warningOnly", False)
                print("PROTECTED: " + sheet["properties"]["title"])


if __name__ == "__main__":
    main()
