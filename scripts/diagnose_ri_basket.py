"""Read basket metadata without submitting putaway."""

import json
from pathlib import Path
import sys
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot.remembered_wms import SessionStore  # noqa: E402 -- project path bootstrap above
from dem_bot.direct_wms import BASE, DirectWms  # noqa: E402 -- project path bootstrap above


def main():
    site, device = sys.argv[1].upper(), sys.argv[2].upper()
    if site not in ("VNDB", "VNDL"):
        raise ValueError("Invalid warehouse")
    client = DirectWms("ri-basket-diagnostic", lambda: {})
    try:
        state_session = SessionStore(ROOT / "data").load()
        if not state_session:
            raise ValueError("Đăng nhập WMS trong app trước.")
        if site not in state_session.get("jars", {}):
            raise ValueError("No saved session for requested warehouse")
        state_session["site"] = site
        client.restore(state_session)
        with client.scope(site):
            page = int(sys.argv[3]) if len(sys.argv) > 3 else 1
            if len(sys.argv) > 4:
                count = int(sys.argv[4])
                if not 1 <= count <= 2000 or not 1 <= page <= 100:
                    raise ValueError("Invalid pagination")
                result = client._json(
                    "GET",
                    BASE + "/api/apps/process/returninbound/"
                    "ristandardputaway/search_device_id?"
                    + urlencode(dict(device_id=device, pageno=page, count=count)),
                )
            else:
                result = client.ri_putaway("list", device, page=page)
            data = result.get("data") or {}
            extra = data.get("extra") or {}
            print(
                json.dumps(
                    {
                        "retcode": result.get("retcode"),
                        "total": data.get("total"),
                        "extra": {
                            k: extra.get(k)
                            for k in ("task_id", "device_id", "is_onhold", "status", "task_type")
                        },
                        "rows": [
                            {k: row.get(k) for k in ("sku_id", "received_qty", "putaway_qty")}
                            for row in data.get("list", [])
                        ],
                    },
                    ensure_ascii=True,
                )
            )
    finally:
        client.close()


if __name__ == "__main__":
    main()
