"""Inspect existing Report Center downloads only; never create or submit tasks."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot import ri_report, ri_filter  # noqa: E402
from dem_bot.direct_wms import DirectWms  # noqa: E402
from dem_bot.remembered_wms import SessionStore  # noqa: E402
from dem_bot.report_protocol import validate_download_url  # noqa: E402
from dem_bot.spreadsheet_io import read_xlsx  # noqa: E402


def main():
    zone = timezone(timedelta(hours=7))
    start = int(datetime(2026, 12, 3, 15, 25, tzinfo=zone).timestamp())
    end = int(datetime(2026, 12, 3, 16, 25, tzinfo=zone).timestamp())
    data_dir = ROOT / "data"
    with closing(sqlite3.connect((data_dir / "bot.sqlite3").as_uri() + "?mode=ro", uri=True)) as cx:
        for command, received, state in cx.execute(
            "SELECT command_text,received_at,state FROM seatalk_command_jobs "
            "WHERE received_at BETWEEN ? AND ? AND command_text LIKE '%sheet%'",
            (start, end),
        ):
            # Only business commands; never dump unrelated logs or account material.
            print(
                "COMMAND",
                datetime.fromtimestamp(received, zone).isoformat(),
                state,
                json.dumps(command, ensure_ascii=True),
            )
    with closing(
        sqlite3.connect((data_dir / "ri-putaway.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as cx:
        for row in cx.execute(
            "SELECT site,task,sku,location,qty,state FROM submit_locations "
            "WHERE site='VNDB' AND sku IN (?,?,?,?) ORDER BY task",
            (
                "43175096607_287034836772",
                "18149910596_39332788821",
                "43785300974_371634734169",
                "22186408275_176218460205",
            ),
        ):
            print("RACK_RECEIPT", json.dumps(row, ensure_ascii=True))
    state = SessionStore(data_dir).load()
    if not state or "VNDB" not in state.get("jars", {}):
        print("NO_SAVED_VNDB_SESSION")
        return
    state["site"] = "VNDB"
    client = DirectWms("ri-history-readonly", lambda: {})
    wanted = {
        "43175096607_287034836772",
        "18149910596_39332788821",
        "22985829929_297049494479",
        "40069389872_261587185450",
        "43785300974_371634734169",
        "22186408275_176218460205",
    }
    try:
        client.restore(state)
        with client.scope("VNDB"):
            tasks = ri_report._tasks(client, start, end)
            relevant = [
                row
                for row in tasks.values()
                if row.get("export_module") == 11
                and row.get("task_type") == 201
                and row.get("task_status") == 2
                and "_VNDB_RI_ORDER_REPORT.xlsx" in row.get("export_file_name", "")
            ]
            print("MATCHING_REPORTS", len(relevant))
            for task in sorted(relevant, key=lambda r: r.get("ctime", 0)):
                print(
                    "REPORT",
                    task["task_id"],
                    datetime.fromtimestamp(task["ctime"], zone).isoformat(),
                )
                raw = ri_report._call(
                    client, "download", url=validate_download_url(task["download_link"])
                )
                book = read_xlsx(raw, max_rows=200001)
                headers = book["rows"][0]
                fields = (
                    "Return ASN",
                    "LM Tracking Number",
                    "SKU",
                    "Received Qty",
                    "Location",
                    "Box ID",
                    "Status",
                    "Sku Quality",
                    "Received Time",
                    "Putting Time",
                    "Done Time",
                )
                for row in book["rows"][1:]:
                    values = {
                        name: row[headers.index(name)]
                        for name in fields
                        if name in headers and headers.index(name) < len(row)
                    }
                    if values.get("SKU") in wanted:
                        print("SOURCE", json.dumps(values, ensure_ascii=True))
                selected = ri_filter.filter_rows(
                    book["rows"],
                    "VNDB",
                    filters={"quality": "damage", "box": "RIB00302", "loc": "RS,TRONG"},
                )
                print("SELECTED", len(selected.rows))
    finally:
        client.close()


if __name__ == "__main__":
    main()
