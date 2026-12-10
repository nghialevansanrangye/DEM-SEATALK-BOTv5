"""Read pending RI task metadata without creating exports or writing Sheets."""

import json
from pathlib import Path
import sys
import time
import io
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot import report_protocol  # noqa: E402 -- project path bootstrap above
from dem_bot.remembered_wms import SessionStore  # noqa: E402 -- project path bootstrap above
from dem_bot.direct_wms import DirectWms  # noqa: E402 -- project path bootstrap above
from dem_bot.ri_report import _tasks  # noqa: E402 -- project path bootstrap above
from dem_bot.ri_filter import read_filtered  # noqa: E402 -- project path bootstrap above


def main():
    site = sys.argv[1].upper()
    if site not in ("VNDB", "VNDL"):
        raise ValueError("Invalid warehouse")
    state = json.loads((ROOT / "data" / "ri-reports" / f"pending-{site}.json").read_text())
    client = DirectWms("ri-diagnostic", lambda: {})
    try:
        state_session = SessionStore(ROOT / "data").load()
        if not state_session:
            raise ValueError("Đăng nhập WMS trong app trước.")
        client.restore(state_session)
        with client.scope(site):
            rows = _tasks(client, state["start"], int(time.time()))
            for key, row in rows.items():
                if key not in state["previous"]:
                    fields = (
                        "task_id",
                        "export_module",
                        "task_type",
                        "ctime",
                        "export_file_name",
                        "task_status",
                        "processed_percentage",
                        "extra_data",
                    )
                    print(json.dumps({k: row.get(k) for k in fields}, ensure_ascii=True))
                    if (
                        row.get("export_file_name", "").endswith(".zip")
                        and "--inspect-zip" in sys.argv
                    ):
                        url = report_protocol.validate_download_url(row["download_link"])
                        content = client._request("GET", url, limit=128 * 1024 * 1024)
                        with zipfile.ZipFile(io.BytesIO(content)) as archive:
                            print(
                                json.dumps([(i.filename, i.file_size) for i in archive.infolist()])
                            )
                            for entry in archive.infolist():
                                with zipfile.ZipFile(io.BytesIO(archive.read(entry))) as book:
                                    print(
                                        "Expanded XLSX bytes:",
                                        sum(i.file_size for i in book.infolist()),
                                    )
                        if "--filter" in sys.argv:
                            filtered = read_filtered(content, site)
                            print(
                                "Source rows:",
                                filtered.source_count,
                                "Selected:",
                                len(filtered.rows),
                            )
            print("New tasks:", len(set(rows) - set(state["previous"])))
    finally:
        client.close()


if __name__ == "__main__":
    main()
