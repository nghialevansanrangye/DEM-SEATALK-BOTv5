"""Interactive Google/SPX sign-in in a dedicated Chrome profile; no extension."""

import json
from pathlib import Path
import subprocess
import threading
import time
from urllib.parse import urlsplit

import requests
import websocket

from .chrome_window import find_chrome
from .browser_lifecycle import close_owned_browser
from .spx_session import SpxError, cookie_value, save_config, validate

_LOCK = threading.Lock()
SEARCH_URL = "https://spx.shopee.vn/api/fleet_order/order/tracking_list/search"


def cookie_config(cookies, user_agent):
    """Keep SPX cookies only, never Google or unrelated browser credentials."""
    selected = {}
    now = time.time()
    for cookie in cookies:
        if cookie.get("domain", "").lstrip(".") != "spx.shopee.vn":
            continue
        if cookie.get("expires", -1) > 0 and cookie["expires"] <= now:
            continue
        if cookie.get("path", "/") != "/":
            continue
        selected[cookie["name"]] = cookie["value"]
    headers = {"user-agent": user_agent, "app": "FMS Portal"}
    if selected.get("spx-admin-device-id"):
        headers["device-id"] = selected["spx-admin-device-id"]
    return validate(
        {"cookie": "; ".join(k + "=" + v for k, v in selected.items()), "headers": headers}
    )


def login(root, shipment_id, timeout=180):
    if not _LOCK.acquire(blocking=False):
        raise SpxError("Đang có cửa sổ đăng nhập SPX. Hoàn tất đăng nhập rồi thử lại.")
    process = sock = http = None
    try:
        http = requests.Session()
        http.trust_env = False
        profile = Path(root).resolve() / "data" / "spx-login-profile"
        profile.mkdir(parents=True, exist_ok=True)
        port_file = profile / "DevToolsActivePort"
        # A previous crashed browser must be closed by its owner, not killed blindly.
        if port_file.exists():
            try:
                old_port = int(port_file.read_text().splitlines()[0])
                if 1024 <= old_port <= 65535:
                    http.get(
                        f"http://127.0.0.1:{old_port}/json/version", timeout=1
                    ).raise_for_status()
                    raise SpxError("Đóng cửa sổ đăng nhập SPX cũ rồi thử lại.")
            except (ValueError, IndexError, requests.RequestException):
                pass
            port_file.unlink(missing_ok=True)
        process = subprocess.Popen(
            [
                str(find_chrome()),
                "--user-data-dir=" + str(profile),
                "--remote-debugging-address=127.0.0.1",
                "--remote-debugging-port=0",
                "--no-first-run",
                "--no-default-browser-check",
                "--new-window",
                "https://spx.shopee.vn/",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + timeout
        port = None
        while time.monotonic() < deadline:
            if port_file.exists():
                try:
                    port = int(port_file.read_text().splitlines()[0])
                    if 1024 <= port <= 65535:
                        break
                except (ValueError, IndexError, OSError):
                    pass
            time.sleep(0.5)
        if port is None:
            raise SpxError("Không mở được cửa sổ đăng nhập SPX.")
        version = http.get(f"http://127.0.0.1:{port}/json/version", timeout=5).json()
        address = version["webSocketDebuggerUrl"]
        parsed = urlsplit(address)
        if (
            parsed.scheme != "ws"
            or parsed.hostname not in ("127.0.0.1", "localhost")
            or parsed.port != port
        ):
            raise SpxError("Kết nối cửa sổ SPX không hợp lệ.")
        sock = websocket.create_connection(address, timeout=5, suppress_origin=True)
        sequence = 0

        def call(method):
            nonlocal sequence
            sequence += 1
            sock.send(json.dumps({"id": sequence, "method": method}))
            while time.monotonic() < deadline:
                reply = json.loads(sock.recv())
                if reply.get("id") == sequence:
                    if "error" in reply:
                        raise SpxError("Không đọc được phiên từ cửa sổ đăng nhập SPX.")
                    return reply.get("result", {})
            raise SpxError("Hết thời gian đăng nhập SPX.")

        while time.monotonic() < deadline:
            cookies = call("Storage.getCookies").get("cookies", [])
            try:
                config = cookie_config(cookies, version.get("User-Agent", ""))
            except SpxError:
                time.sleep(1)
                continue
            # Validate with the same read-only batch search endpoint used by the bot;
            # unlike detail/tracking_info, it returns retcode 0 even if shipment_id is out of station scope.
            response = http.post(
                SEARCH_URL,
                json={"count": 1, "page_no": 1, "search_id_list": [shipment_id]},
                headers={
                    **config["headers"],
                    "accept": "application/json, text/plain, */*",
                    "content-type": "application/json;charset=UTF-8",
                    "origin": "https://spx.shopee.vn",
                    "referer": "https://spx.shopee.vn/",
                    "Cookie": config["cookie"],
                    "x-csrftoken": cookie_value(config["cookie"], "csrftoken"),
                },
                timeout=10,
                allow_redirects=False,
            )
            try:
                body = response.json()
            except ValueError:
                body = {}
            if (
                response.status_code == 200
                and type(body.get("retcode")) is int
                and body["retcode"] == 0
            ):
                save_config(root, config)
                return
            time.sleep(3)
        raise SpxError(
            "Chưa hoàn tất đăng nhập SPX trong 3 phút. Chạy lại và đăng nhập Google trong cửa sổ SPX."
        )
    except SpxError:
        raise
    except Exception:
        raise SpxError(
            "Không lấy được phiên SPX. Kiểm tra cửa sổ đăng nhập Google rồi thử lại."
        ) from None
    finally:
        try:
            close_owned_browser(socket=sock, process=process, http=http)
        finally:
            _LOCK.release()
