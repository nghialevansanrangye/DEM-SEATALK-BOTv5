"""Parse pasted WMS session text as data; never execute cURL."""

import re
import shlex
from urllib.parse import urlsplit

from . import wms_sessions


def parse_session(text):
    try:
        if not isinstance(text, str) or not 0 < len(text) <= 60000:
            raise ValueError()
        text = text.strip()
        cookie, agent = text, ""
        if text.startswith(("curl ", "curl.exe ")):
            parts = shlex.split(
                text.replace("\\\r\n", "")
                .replace("\\\n", "")
                .replace("^\r\n", "")
                .replace("^\n", "")
            )
            iterator = iter(parts[1:])
            cookie, url = "", ""
            for part in iterator:
                if part in ("-H", "--header"):
                    name, sep, value = next(iterator).partition(":")
                    if not sep:
                        raise ValueError()
                    if name.lower() == "cookie":
                        cookie = value.strip()
                    elif name.lower() == "user-agent":
                        agent = value.strip()
                elif part in ("-b", "--cookie"):
                    cookie = next(iterator)
                elif part in ("-A", "--user-agent"):
                    agent = next(iterator)
                elif part == "--url":
                    url = next(iterator)
                elif part.startswith("https://"):
                    url = part
                elif part in ("-X", "--request", "--data", "--data-raw", "--data-binary", "-d"):
                    next(iterator)
                elif part not in ("--compressed", "--silent", "-s", "--location"):
                    raise ValueError()
            parsed = urlsplit(url)
            if (
                parsed.scheme != "https"
                or parsed.hostname != "wms.ssc.shopee.vn"
                or parsed.username
                or parsed.password
                or parsed.port not in (None, 443)
            ):
                raise ValueError()
        elif text.lower().startswith("cookie:"):
            cookie = text.partition(":")[2].strip()
        if not cookie or any(ord(c) < 32 or ord(c) > 126 for c in cookie + agent):
            raise ValueError()
        records, names = [], {}
        for part in cookie.split(";"):
            if not part.strip():
                continue
            name, sep, value = part.strip().partition("=")
            if not sep or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                raise ValueError()
            if name in names:
                if names[name] != value:
                    raise ValueError()
                continue
            names[name] = value
            records.append(
                dict(name=name, value=value, domain="wms.ssc.shopee.vn", path="/", secure=True)
            )
        _, _, account = wms_sessions.cookie_context(records)
        if not account.isdigit() or not any(
            c["name"] == "wms_user_skey" and c["value"] for c in records
        ):
            raise ValueError()
        return {"browser_cookies": records, "user_agent": agent}
    except (ValueError, TypeError, StopIteration):
        raise ValueError(
            "Dán cURL (Copy as cURL Bash) hoặc Cookie của WMS đã đăng nhập, có kho VNDB/VNDL."
        ) from None
