"""User sign-in on the official WMS page in an app-owned Chrome window.

Only WMS cookies leave this persistent browser. Warehouse selection is performed
by WMS's own menu, then each captured jar is verified without registering it.
No extension, password collection, or personal Chrome profile is involved.
"""

import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit

import requests
import websocket

from .chrome_window import find_chrome
from .direct_wms import BASE, DirectWms
from . import wms_sessions
from .wms_profile import ProfileBusy, ProfileLease, clear_profile, has_profile  # noqa: F401

SITES = ("VNDL", "VNDB")


class LoginError(ValueError):
    pass


class PageLoading(LoginError):
    """A navigation destroyed the current CDP execution context; retry it."""


def wms_page(url):
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname == "wms.ssc.shopee.vn"
            and parsed.port in (None, 443)
            and not parsed.username
            and not parsed.password
            and not any(word in parsed.path.lower() for word in ("login", "callback"))
        )
    except (ValueError, TypeError):
        return False


def captured_config(cookies, user_agent, now=None):
    """Keep only bounded, unexpired WMS cookies, including HttpOnly cookies."""
    now = time.time() if now is None else now
    records = []
    if not isinstance(cookies, list) or len(cookies) > 500:
        raise LoginError("Không đọc được phiên WMS trong cửa sổ đăng nhập.")
    for item in cookies:
        if not isinstance(item, dict):
            raise LoginError("Phiên trình duyệt WMS không hợp lệ.")
        if str(item.get("domain", "")).lstrip(".").lower() not in (
            "ssc.shopee.vn",
            "wms.ssc.shopee.vn",
        ):
            continue
        expiry = item.get("expires", -1)
        if not isinstance(expiry, (int, float)):
            raise LoginError("Thời hạn phiên WMS không hợp lệ.")
        if expiry > 0 and expiry <= now:
            continue
        records.append(
            dict(
                name=item.get("name"),
                value=item.get("value"),
                domain=item["domain"],
                path=item.get("path", "/"),
                secure=bool(item.get("secure", False)),
                expires=int(expiry) if expiry > 0 else None,
            )
        )
    config = {"browser_cookies": records, "user_agent": user_agent}
    try:
        site, account, _ = DirectWms._browser_records(config)
        DirectWms._warehouse_browser_records(site, config)
    except ValueError:
        raise LoginError("Đang chờ WMS hoàn tất đăng nhập và xác nhận kho.") from None
    return site, account, config


def allowed_sites(info, account):
    from .wms_identity import allowed_sites as server_allowed_sites

    try:
        return server_allowed_sites(info, account)
    except ValueError as error:
        raise LoginError(str(error)) from None


# Return only account/warehouse metadata, never email, secrets, or remote error text.
LOGIN_INFO = """(async () => {
  if (location.origin !== 'https://wms.ssc.shopee.vn') return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 7000);
  try {
    const response = await fetch('/api/v2/apps/system/user/get_login_info', {
      credentials:'same-origin', cache:'no-store', signal:controller.signal,
      headers:{'accept':'application/json','x-cctv-tenant-id':'WMS'}});
    if (!response.ok) return null;
    const body = await response.json();
    if (body.retcode !== 0 || !body.data) return null;
    const {user_id, whs_all, whs_id_country} = body.data;
    return {user_id, whs_all, whs_id_country};
  } catch (_) { return null; } finally { clearTimeout(timer); }
})()"""


def selection_script(site):
    if site not in SITES:
        raise LoginError("Kho WMS không hợp lệ.")
    # Use WMS's menu method, including its feature-flag-specific switch protocol.
    # Do not forge selectors or replay login callback/nonces.
    return """(() => {
      if (location.origin !== 'https://wms.ssc.shopee.vn') return false;
      const site = %s;
      for (const element of Array.from(document.querySelectorAll('*')).slice(0, 15000)) {
        const menu = element.__vue__;
        if (menu && typeof menu.localeChange === 'function' && Array.isArray(menu.whsList)
            && menu.whsList.some(item => item.whs_id === site)) {
          menu.localeChange(site);
          return true;
        }
      }
      return false;
    })()""" % json.dumps(site)


class LoginBrowser:
    def __init__(self, data_dir, stop_event):
        self.stop_event = stop_event
        self.data_dir = Path(data_dir).resolve()
        self.profile = None
        self.process = self.socket = None
        self.sequence = 0
        self.sessions = {}
        self.user_agent = ""
        self.silent = False
        self.deadline = None
        self.lease = None
        self.http = requests.Session()
        self.http.trust_env = False
        self.credentials = None
        self.submitted_login = False
        self.continued_login = False

    def auto_sign_in(self):
        """One credential submission per recovery, restricted to the observed WMS SSO."""
        from . import wms_autologin

        if self.credentials is None:
            return False
        for target in self.call("Target.getTargets").get("targetInfos", []):
            parsed = urlsplit(target.get("url", ""))
            if (
                target.get("type") != "page"
                or parsed.scheme != "https"
                or parsed.port not in (None, 443)
            ):
                continue
            if parsed.username or parsed.password:
                continue
            origin = parsed.scheme + "://" + parsed.netloc
            if origin not in (BASE, wms_autologin.LOGIN_ORIGIN):
                continue
            target_id = target["targetId"]
            if target_id not in self.sessions:
                self.sessions[target_id] = self.call(
                    "Target.attachToTarget", {"targetId": target_id, "flatten": True}
                )["sessionId"]
            session = self.sessions[target_id]
            if origin == BASE and not self.continued_login:
                self.continued_login = (
                    self.evaluate(
                        session,
                        """(() => {
                  if(location.origin!=='https://wms.ssc.shopee.vn') return false;
                  const b=Array.from(document.querySelectorAll('button')).find(
                    x=>x.innerText.trim()==='Continue to use' && x.getClientRects().length);
                  if(!b) return false; b.click(); return true;
                })()""",
                    )
                    is True
                )
            elif origin == wms_autologin.LOGIN_ORIGIN and not self.submitted_login:
                # Mark before submitting: a navigation/timeout must never replay a password.
                self.submitted_login = True
                try:
                    submitted = self.evaluate(session, wms_autologin.form_script(self.credentials))
                except PageLoading:
                    return True  # Navigation may mean success; verify the account next loop.
                except Exception:
                    raise LoginError(
                        "Chưa xác nhận được lượt tự đăng nhập WMS; không gửi lại mật khẩu."
                    ) from None
                if submitted is False:
                    self.submitted_login = False  # Form not loaded; no input or submit happened.
                elif submitted is not True:
                    raise LoginError(
                        "Trang đăng nhập WMS chưa xác nhận thao tác; không gửi lại mật khẩu."
                    )
        return self.submitted_login

    def start(self):
        self.check_cancelled()
        if self.silent and not has_profile(self.data_dir):
            raise LoginError("Chưa có hồ sơ WMS đã đăng nhập. Bấm Đăng nhập WMS để kết nối.")
        self.lease = ProfileLease(self.data_dir).acquire()
        self.check_cancelled()
        # Logout may have revoked the profile while this recovery waited to start.
        if self.silent and not has_profile(self.data_dir):
            raise LoginError("Hồ sơ WMS đã đăng xuất. Bấm Đăng nhập WMS để kết nối.")
        self.profile = self.lease.prepare(allow_revoked=not self.silent)
        self.check_cancelled()
        options = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        self.process = subprocess.Popen(
            [
                str(find_chrome()),
                "--user-data-dir=" + str(self.profile),
                "--remote-debugging-address=127.0.0.1",
                "--remote-debugging-port=0",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-sync",
                *(["--headless=new", "--disable-gpu"] if self.silent else ["--new-window"]),
                BASE + "/home",
            ],
            **options,
        )
        port_file = self.profile / "DevToolsActivePort"
        deadline = self.bounded_deadline(25)
        while time.monotonic() < deadline:
            self.check_cancelled()
            if self.process.poll() is not None:
                raise LoginError(
                    "Chrome chưa mở được hồ sơ WMS riêng của DEM. Đóng cửa sổ WMS của DEM rồi thử lại."
                )
            try:
                lines = port_file.read_text(encoding="utf-8").splitlines()
                port = int(lines[0])
                endpoint = lines[1]
                if not 1024 <= port <= 65535:
                    raise ValueError()
                response = self.http.get(
                    f"http://127.0.0.1:{port}/json/version",
                    timeout=max(0.1, min(3, deadline - time.monotonic())),
                )
                response.raise_for_status()
                metadata = response.json()
                address = metadata["webSocketDebuggerUrl"]
                parsed = urlsplit(address)
                if (
                    parsed.scheme != "ws"
                    or parsed.hostname != "127.0.0.1"
                    or parsed.port != port
                    or not parsed.path.startswith("/devtools/browser/")
                    or parsed.path != endpoint
                    or parsed.username
                    or parsed.password
                    or parsed.query
                    or parsed.fragment
                ):
                    raise LoginError("Địa chỉ cửa sổ đăng nhập không hợp lệ.")
                self.socket = websocket.create_connection(
                    address,
                    timeout=max(0.1, min(0.5, deadline - time.monotonic())),
                    suppress_origin=True,
                )
                self.user_agent = metadata.get("User-Agent", "")
                return
            except LoginError:
                raise
            except (OSError, ValueError, KeyError, IndexError, requests.RequestException):
                if self.stop_event.wait(0.3):
                    self.check_cancelled()
        raise LoginError("Không mở được cửa sổ đăng nhập WMS. Kiểm tra Chrome rồi thử lại.")

    def check_cancelled(self):
        if self.stop_event.is_set():
            raise LoginError("Đã hủy đăng nhập WMS.")
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise LoginError(
                "Chưa phục hồi được phiên WMS trong thời gian chờ. Thử lại khi mạng ổn định."
            )

    def bounded_deadline(self, seconds):
        candidate = time.monotonic() + seconds
        return candidate if self.deadline is None else min(candidate, self.deadline)

    def call(self, method, params=None, *, session=None):
        self.check_cancelled()
        if self.socket is None:
            raise LoginError("Cửa sổ đăng nhập WMS đã đóng.")
        self.sequence += 1
        message = {"id": self.sequence, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        try:
            self.socket.send(json.dumps(message))
            deadline = self.bounded_deadline(12)
            while time.monotonic() < deadline:
                self.check_cancelled()
                try:
                    raw = self.socket.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not raw or len(raw) > 2 * 1024 * 1024:
                    raise LoginError("Không đọc được phản hồi cửa sổ đăng nhập WMS.")
                reply = json.loads(raw)
                if reply.get("id") == message["id"]:
                    if "error" in reply:
                        error = reply["error"]
                        detail = str(error.get("message", "")) if isinstance(error, dict) else ""
                        if any(
                            marker in detail.lower()
                            for marker in (
                                "context was destroyed",
                                "cannot find context",
                                "cannot find default execution context",
                                "session with given id not found",
                                "no target with given id",
                                "target closed",
                                "inspected target navigated",
                            )
                        ):
                            self.sessions.clear()
                            raise PageLoading("Trang WMS đang tải lại. Chờ đăng nhập hoàn tất.")
                        raise LoginError(
                            "Không đọc được cửa sổ WMS. Đóng cửa sổ đăng nhập rồi thử lại."
                        )
                    return reply.get("result", {})
        except LoginError:
            raise
        except (websocket.WebSocketException, OSError, ValueError):
            raise LoginError(
                "Cửa sổ đăng nhập WMS không còn kết nối. Bấm Đăng nhập WMS để thử lại."
            ) from None
        raise LoginError("Cửa sổ WMS phản hồi chậm. Kiểm tra mạng rồi đăng nhập lại.")

    def evaluate(self, session, expression):
        result = self.call(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
            session=session,
        )
        if result.get("exceptionDetails"):
            return None
        return result.get("result", {}).get("value")

    def snapshot(self):
        targets = self.call("Target.getTargets").get("targetInfos", [])
        if not any(target.get("type") == "page" for target in targets):
            raise LoginError("Cửa sổ đăng nhập đã đóng. Bấm Đăng nhập WMS để mở lại.")
        for target in targets:
            if target.get("type") != "page" or not wms_page(target.get("url", "")):
                continue
            target_id = target["targetId"]
            if target_id not in self.sessions:
                self.sessions[target_id] = self.call(
                    "Target.attachToTarget", {"targetId": target_id, "flatten": True}
                )["sessionId"]
            session = self.sessions[target_id]
            info = self.evaluate(session, LOGIN_INFO)
            if not info:
                continue
            account = str(info.get("user_id", ""))
            if not account.isdigit():
                continue
            sites = allowed_sites(info, account)
            cookies = self.call(
                "Network.getCookies",
                {"urls": [BASE + "/", BASE + wms_sessions.PATH]},
                session=session,
            ).get("cookies", [])
            try:
                site, cookie_account, config = captured_config(cookies, self.user_agent)
            except LoginError:
                # A valid login may initially have another warehouse selected.
                # Keep its page context so the official WMS menu can select ours.
                site, cookie_account, config = None, account, None
            if cookie_account != account:
                raise LoginError("Tài khoản WMS chưa đồng nhất. Đăng nhập lại bằng một tài khoản.")
            return {
                "site": site,
                "account": account,
                "config": config,
                "sites": sites,
                "session": session,
            }
        return None

    def select(self, snapshot, site):
        return self.evaluate(snapshot["session"], selection_script(site)) is True

    def close(self):
        from .browser_lifecycle import close_owned_browser

        try:
            close_owned_browser(
                socket=self.socket,
                process=self.process,
                http=self.http,
                request_id=self.sequence + 1,
            )
        finally:
            self.socket = None
            # Preserve Chrome's cookie/SSO storage for the next owned launch.
            # A live orphan endpoint makes the next lease busy rather than
            # allowing attachment to, or termination of, an unrelated process.
            if self.lease is not None:
                self.lease.close()
                self.lease = None


def login(
    data_dir,
    *,
    stop_event,
    progress,
    timeout=300,
    browser_factory=LoginBrowser,
    probe=None,
    silent=False,
    expected_account=None,
    requested_sites=None,
    credentials=None,
):
    if expected_account is not None:
        expected_account = str(expected_account)
        if not expected_account.isdigit():
            raise LoginError("Tài khoản WMS cần phục hồi không hợp lệ.")
    if silent and expected_account is None:
        raise LoginError("Chưa xác định tài khoản WMS cần phục hồi.")
    if credentials is not None and (not silent or credentials.account != expected_account):
        raise LoginError("Thông tin tự đăng nhập không khớp tài khoản WMS cần phục hồi.")
    requested = set(SITES) if requested_sites is None else set(requested_sites)
    if not requested or requested - set(SITES):
        raise LoginError("Kho WMS cần kết nối không hợp lệ.")
    browser = browser_factory(data_dir, stop_event)
    configurations = {}
    account = None
    selected = None
    last_request = 0.0
    deadline = time.monotonic() + timeout
    browser.silent = silent
    browser.credentials = credentials
    browser.deadline = deadline
    if probe is None:

        def probe(site, config):
            return DirectWms.probe_browser_session(site, config, deadline=deadline)

    try:
        if stop_event.is_set():
            raise LoginError("Đã hủy đăng nhập WMS.")
        browser.start()
        progress(
            "Đang khôi phục phiên WMS từ hồ sơ đã đăng nhập…"
            if silent
            else "Đăng nhập WMS bằng tài khoản của bạn. App sẽ tự kết nối VNDL và VNDB."
        )
        while time.monotonic() < deadline:
            if stop_event.is_set():
                raise LoginError("Đã hủy đăng nhập WMS.")
            try:
                snapshot = browser.snapshot()
            except PageLoading:
                snapshot = None
            if snapshot:
                if expected_account is not None and snapshot["account"] != expected_account:
                    raise LoginError("Hồ sơ WMS thuộc tài khoản khác. Chưa thay phiên hiện tại.")
                if account is not None and snapshot["account"] != account:
                    raise LoginError(
                        "Tài khoản WMS đã đổi trong lúc kết nối. Đăng nhập lại bằng một tài khoản."
                    )
                account = snapshot["account"]
                authorized = snapshot["sites"] & requested
                if requested_sites is not None and requested - snapshot["sites"]:
                    raise LoginError("Tài khoản này chưa có quyền kho WMS cần phục hồi.")
                if not authorized:
                    raise LoginError("Tài khoản này chưa có quyền VNDL hoặc VNDB.")
                site = snapshot["site"]
                if site in authorized and site not in configurations:
                    progress("Đã đăng nhập. Đang xác nhận kết nối " + site + "…")
                    try:
                        result = probe(site, snapshot["config"])
                    except Exception:
                        result = None
                    if stop_event.is_set():
                        raise LoginError("Đã hủy đăng nhập WMS.")
                    if time.monotonic() >= deadline:
                        break
                    if result and result.get("account") == account and result.get("site") == site:
                        configurations[site] = result.get("config", snapshot["config"])
                        selected = None
                missing = [
                    site for site in SITES if site in authorized and site not in configurations
                ]
                if not missing:
                    # Critical: verify the first captured jar AFTER switching to
                    # the second warehouse. Never report readiness from selectors.
                    progress("Đang kiểm tra lại các phiên kho độc lập…")
                    for target, config in configurations.items():
                        try:
                            result = probe(target, config)
                        except Exception:
                            raise LoginError(
                                target + ": WMS chưa giữ được phiên sau khi chuyển kho. "
                                "Chưa thay phiên hiện tại; đăng nhập lại để thử kết nối."
                            ) from None
                        if stop_event.is_set():
                            raise LoginError("Đã hủy đăng nhập WMS.")
                        if time.monotonic() >= deadline:
                            raise LoginError("Chưa xác nhận xong phiên WMS trong thời gian chờ.")
                        if (
                            not isinstance(result, dict)
                            or result.get("account") != account
                            or result.get("site") != target
                        ):
                            raise LoginError("WMS chưa xác nhận cùng tài khoản cho các kho.")
                        configurations[target] = result.get("config", config)
                    if stop_event.is_set():
                        raise LoginError("Đã hủy đăng nhập WMS.")
                    return {"warehouse_sessions": configurations}
                target = missing[0]
                if target != site and (selected != target or time.monotonic() - last_request > 15):
                    prefix = (
                        ("Đã kết nối " + ", ".join(configurations) + ". ") if configurations else ""
                    )
                    progress(prefix + "Đang kết nối " + target + "…")
                    try:
                        switched = browser.select(snapshot, target)
                    except PageLoading:
                        switched = True
                    if switched:
                        selected, last_request = target, time.monotonic()
            elif credentials is not None:
                try:
                    browser.auto_sign_in()
                except PageLoading:
                    pass
            if stop_event.wait(1):
                raise LoginError("Đã hủy đăng nhập WMS.")
        raise LoginError(
            "Chưa hoàn tất đăng nhập và kết nối các kho. Bấm Đăng nhập WMS để thử lại."
        )
    except (LoginError, ProfileBusy):
        raise
    except Exception:
        raise LoginError(
            "Chưa mở được kết nối đăng nhập WMS. Kiểm tra Chrome và mạng rồi thử lại."
        ) from None
    finally:
        try:
            browser.close()
        except Exception:
            pass  # Cleanup must not replace a login result or its original error.
