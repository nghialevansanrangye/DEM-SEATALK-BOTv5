"""Inspect public WMS login code and sanitized session metadata; never log cookies."""

import json
from pathlib import Path
import re
import sys
from urllib.parse import urljoin

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot.direct_wms import DirectWms, BASE  # noqa: E402
from dem_bot.remembered_wms import SessionStore  # noqa: E402


def main():
    if "--public" in sys.argv:
        page = requests.get(BASE + "/home", timeout=20)
        scripts = re.findall(r"<script[^>]+src=[\"\']([^\"\']+)", page.text)
        for path in scripts:
            url = urljoin(BASE, path)
            if not url.startswith(BASE + "/"):
                continue
            content = requests.get(url, timeout=25).text
            patterns = (
                "15144:function|function m\\(\\)|function _\\(\\)|function T\\(\\)|"
                "setting_whs_v2|switchWarehouse|changeWarehouse"
            )
            for match in re.finditer(patterns, content):
                print("PUBLIC_CODE", content[max(0, match.start() - 150) : match.end() + 800])
        return
    saved = SessionStore(ROOT / "data").load()
    if not saved:
        print("NO_SESSION")
        return
    client = DirectWms("login-diagnostic", lambda: {})
    try:
        client.restore(saved)
        for site, transport in client._site_transports.items():
            result = transport._json("GET", BASE + "/api/v2/apps/system/user/get_login_info")
            data = result.get("data", {})
            print(
                "LOGIN_INFO",
                site,
                result.get("retcode"),
                "KEYS",
                list(data) if isinstance(data, dict) else type(data).__name__,
            )
            if isinstance(data, dict):
                for key, value in data.items():
                    if any(term in key.lower() for term in ("whs", "warehouse", "setting")):
                        print("WAREHOUSE_FIELD", key, json.dumps(value, ensure_ascii=True))
    finally:
        client.close()


if __name__ == "__main__":
    main()
