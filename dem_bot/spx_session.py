"""Keep the supplied SPX HTTP context in Windows credentials, never source files."""

import base64
import json
import re
import shlex
import uuid
from urllib.parse import urlsplit

import keyring

from pathlib import Path


def credential_key(root):
    return str(Path(root).resolve()).casefold()


SERVICE = "DEM-SPX-Session"
HEADERS = frozenset(
    {
        "accept",
        "accept-language",
        "app",
        "content-type",
        "device-id",
        "origin",
        "priority",
        "referer",
        "pg-i",
        "sec-ch-ua",
        "sec-ch-ua-mobile",
        "sec-ch-ua-platform",
        "sec-fetch-dest",
        "sec-fetch-mode",
        "sec-fetch-site",
        "user-agent",
        "x-csrftoken",
        "x-sap-ri",
        "x-sap-sec",
        "x-sz-sdk-version",
    }
)
EPHEMERAL_HEADERS = frozenset({"pg-i", "x-sap-ri", "x-sap-sec"})
STRIPPED_CURL_HEADERS = EPHEMERAL_HEADERS | frozenset({"x-csrftoken", "content-length"})


class SpxError(ValueError):
    """Only safe, locally authored text may be shown to the bot user."""


class SpxLoginRequired(SpxError):
    pass


class SpxRequestRejected(SpxError):
    """A 403 permits one session refresh, but does not prove session expiry."""


def strip_ephemeral_headers(headers):
    """Drop one-time/anti-bot signature headers that cause HTTP 403 when replayed."""
    return {name: value for name, value in dict(headers).items() if name not in EPHEMERAL_HEADERS}


def parse_curl(text):
    """Parse Chrome's Bash cURL for spx.shopee.vn without executing shell commands."""
    try:
        if not isinstance(text, str) or len(text) > 128 * 1024:
            raise ValueError()
        parts = shlex.split(text.replace("\\\r\n", "").replace("\\\n", ""), posix=True)
        if not parts or parts.pop(0) not in ("curl", "curl.exe"):
            raise ValueError()
        url, headers, cookie = None, {}, ""
        iterator = iter(parts)
        for part in iterator:
            if part == "--url":
                url = next(iterator)
            elif part in ("-H", "--header"):
                name, separator, value = next(iterator).partition(":")
                if not separator:
                    raise ValueError()
                name, value = name.strip().lower(), value.strip()
                if name == "cookie":
                    cookie = value
                elif name in HEADERS and name not in STRIPPED_CURL_HEADERS:
                    headers[name] = value
            elif part in ("-b", "--cookie"):
                cookie = next(iterator)
            elif part in ("--data-raw", "--data", "-d", "-X", "--request"):
                next(iterator)
            elif part in ("--compressed", "--silent", "-s"):
                continue
            elif part.startswith("https://"):
                url = part
            else:
                raise ValueError()
        parsed = urlsplit(url or "")
        if parsed.scheme != "https" or parsed.hostname != "spx.shopee.vn":
            raise ValueError()
        if "device-id" not in headers:
            device_id = cookie_value(cookie, "spx-admin-device-id")
            if device_id:
                headers["device-id"] = device_id
        headers.setdefault("app", "FMS Portal")
        return validate({"cookie": cookie, "headers": headers})
    except SpxError:
        raise
    except (ValueError, TypeError, StopIteration):
        raise SpxError("Cần cURL Bash hợp lệ của spx.shopee.vn.") from None


def cookie_value(cookie, name):
    for part in cookie.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key == name:
            return value
    return ""


def validate(config):
    if not isinstance(config, dict):
        raise SpxError("Cấu hình phiên SPX không hợp lệ.")
    cookie, headers = config.get("cookie"), config.get("headers", {})
    if (
        not isinstance(cookie, str)
        or not 0 < len(cookie) <= 16384
        or any(ord(c) < 32 or ord(c) > 126 for c in cookie)
        or not all(cookie_value(cookie, key) for key in ("spx_uk", "spx_uid", "csrftoken"))
    ):
        raise SpxError("Cookie SPX thiếu hoặc không hợp lệ.")
    if not isinstance(headers, dict) or len(headers) > 60:
        raise SpxError("Header SPX không hợp lệ.")
    for name, value in headers.items():
        if (
            not isinstance(name, str)
            or (name not in HEADERS and not re.fullmatch(r"[0-9a-f]{8}", name))
            or not isinstance(value, str)
            or len(value) > 8192
            or any(ord(c) < 32 or ord(c) > 126 for c in value)
        ):
            raise SpxError("Header SPX không hợp lệ.")
    if len(json.dumps(config)) > 65536:
        raise SpxError("Cấu hình phiên SPX quá lớn.")
    return {"cookie": cookie, "headers": dict(headers)}


def _old_chunks(raw, key):
    try:
        manifest = json.loads(raw or "{}")
        if (
            manifest.get("version") == 1
            and re.fullmatch(r"[0-9a-f]{32}", manifest.get("revision", ""))
            and type(manifest.get("chunks")) is int
            and 1 <= manifest["chunks"] <= 100
        ):
            return [f'{key}:{manifest["revision"]}:{i}' for i in range(manifest["chunks"])]
    except (ValueError, TypeError, AttributeError):
        pass
    return []


def save_config(root, config):
    config = validate(config)
    key, revision = credential_key(root), uuid.uuid4().hex
    encoded = base64.b64encode(json.dumps(config).encode()).decode("ascii")
    chunks = [encoded[i : i + 1000] for i in range(0, len(encoded), 1000)]
    written = []
    try:
        previous = keyring.get_password(SERVICE, key)
        for index, chunk in enumerate(chunks):
            name = f"{key}:{revision}:{index}"
            keyring.set_password(SERVICE, name, chunk)
            written.append(name)
        keyring.set_password(
            SERVICE, key, json.dumps({"version": 1, "revision": revision, "chunks": len(chunks)})
        )
    except Exception:
        for name in written:
            try:
                keyring.delete_password(SERVICE, name)
            except Exception:
                pass
        raise SpxError("Không lưu được phiên SPX vào kho thông tin đăng nhập Windows.") from None
    for name in _old_chunks(previous, key):
        try:
            keyring.delete_password(SERVICE, name)
        except Exception:
            pass


def load_config(root):
    key = credential_key(root)
    try:
        raw = keyring.get_password(SERVICE, key)
        if not raw:
            raise SpxLoginRequired("Chưa có phiên SPX để kiểm tra trạng thái.")
        if not raw.startswith("{"):
            return validate({"cookie": raw, "headers": {}})
        names = _old_chunks(raw, key)
        if not names:
            raise SpxError("Cấu hình phiên SPX bị thiếu hoặc hỏng.")
        chunks = [keyring.get_password(SERVICE, name) for name in names]
        if not all(isinstance(chunk, str) and len(chunk) <= 1000 for chunk in chunks):
            raise SpxError("Cấu hình phiên SPX bị thiếu hoặc hỏng.")
        return validate(json.loads(base64.b64decode("".join(chunks), validate=True)))
    except SpxError:
        raise
    except Exception:
        raise SpxError("Không đọc được phiên SPX đã lưu; chưa thể xác minh trạng thái.") from None
