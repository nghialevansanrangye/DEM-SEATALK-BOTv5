"""Read-only, redacted check of the saved WMS session for both warehouses."""

from pathlib import Path
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot.direct_wms import BASE, DirectWms  # noqa: E402
from dem_bot.remembered_wms import SessionStore  # noqa: E402
from dem_bot.wms_sessions import PATH  # noqa: E402


def main():
    data_dir = Path(__file__).resolve().parents[1] / "data"
    saved = SessionStore(data_dir).load()
    if not saved:
        print("No saved WMS session")
        return
    for site in ("VNDL", "VNDB"):
        jar = saved.get("jars", {}).get(site)
        if not jar:
            print(site, "no saved jar")
            continue
        connection = DirectWms("read-only-diagnostic", lambda: None)
        connection.site = site
        connection.user_agent = saved.get("user_agent", "")
        for record in jar:
            connection.session.cookies.set_cookie(requests.cookies.create_cookie(**record))
        now = int(time.time())
        urls = (
            ("login_info", BASE + "/api/v2/apps/system/user/get_login_info"),
            (
                "report",
                BASE
                + "/api/v2/apps/basic/reportcenter/search_export_task?"
                + urlencode(
                    dict(pageno=1, count=1, is_myself=1, start_time=now - 86400, end_time=now)
                ),
            ),
            (
                "inventory",
                BASE
                + PATH
                + "?"
                + urlencode(
                    dict(
                        count=20, pageno=1, location_id=site + "-NRP-01-01-1-10", include_batch="N"
                    )
                ),
            ),
        )
        try:
            for label, url in urls:
                try:
                    result = connection._json("GET", url)
                    retcode = result.get("retcode")
                    print(
                        site, label, "HTTP 200", "retcode", retcode if type(retcode) is int else "?"
                    )
                except HTTPError as error:
                    print(site, label, "HTTP", error.code)
                    error.close()
                except ValueError as error:
                    print(site, label, type(error).__name__)
        finally:
            connection.session.close()


if __name__ == "__main__":
    main()
