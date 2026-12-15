"""Private loopback pages used only by the native desktop window."""

from http.cookies import SimpleCookie
import html
import json
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit
from .application import data_directory
from dem_tool import server as workspace_server
from dem_tool.context import WorkspaceContext

API_METHODS = frozenset(
    {
        "login_wms",
        "autologin_status",
        "save_autologin",
        "remove_autologin",
        "import_wms_session",
        "logout_wms",
        "check_wms",
        "status",
        "application_info",
        "settings_status",
        "save_sheet_sources",
        "configure_application",
        "open_data_folder",
        "execute",
        "ai_settings",
        "gemini_settings",
        "gemini_question",
        "public_chat_history",
        "clear_conversation",
        "open_report",
        "open_workbench",
        "open_qc",
        "close_qc",
        "close_workbench",
        "quit_bot",
        "setup_api",
        "get_email_recipients",
        "save_email_recipients",
        "mail_threads",
        "save_qc_scan_state",
        "arriving",
    }
)


class DesktopAccess:
    def __init__(self):
        self.origin = None
        self.window_title = "DEM Bot"
        self.bot_window_title = "DEM Bot"
        self.qc_window_title = "DEM QC"
        self.api_handler = None
        self.cookie = secrets.token_urlsafe(32)
        self._tickets = {}
        self._ticket_surfaces = {}
        self._lock = threading.Lock()

    def open_url(self, surface="workbench"):
        if surface not in ("workbench", "bot", "qc"):
            raise ValueError("Giao diện desktop không hợp lệ.")
        with self._lock:
            self._tickets = {
                key: expiry for key, expiry in self._tickets.items() if expiry > time.monotonic()
            }
            self._ticket_surfaces = {
                key: value for key, value in self._ticket_surfaces.items() if key in self._tickets
            }
            ticket = secrets.token_urlsafe(32)
            self._tickets[ticket] = time.monotonic() + 120
            self._ticket_surfaces[ticket] = surface
        return self.origin + "/desktop/open?ticket=" + ticket

    def consume_surface(self, ticket):
        with self._lock:
            expiry = self._tickets.pop(ticket, 0)
            surface = self._ticket_surfaces.pop(ticket, None)
            return surface if expiry > time.monotonic() else None

    def consume(self, ticket):
        return self.consume_surface(ticket) is not None

    def local_request(self, handler):
        expected = urlsplit(self.origin)
        origin = handler.headers.get("Origin")
        return (
            handler.client_address[0] == "127.0.0.1"
            and handler.headers.get("Host") == expected.netloc
            and (origin is None or origin == self.origin)
        )


def handler_factory(public_dir, access):
    public_dir = Path(public_dir)
    project_dir = Path(__file__).resolve().parents[1]
    dem_tool_dir = project_dir / "dem_tool"
    data_dir = data_directory(public_dir.parent) / "dem_tool"
    controller = getattr(access.api_handler, "__self__", None)
    workspace = WorkspaceContext(data_dir, dem_tool_dir / "public", controller)

    resources = {
        "/dem-bot": ("index.html", "text/html; charset=utf-8"),
        "/qc": ("index.html", "text/html; charset=utf-8"),
        "/bot.js": ("bot.js", "text/javascript; charset=utf-8"),
        "/wms-manual.js": ("wms-manual.js", "text/javascript; charset=utf-8"),
        "/bot.css": ("bot.css", "text/css; charset=utf-8"),
    }

    class Handler(workspace_server.Handler):
        context = workspace

        def log_message(self, *_args):
            pass

        def send_bytes(self, payload, content_type, filename=None, status=200):
            if content_type.startswith("text/html"):
                payload = payload.replace(
                    b"__DEM_WINDOW_TITLE__",
                    html.escape(access.window_title, quote=True).encode("utf-8"),
                )
            return super().send_bytes(payload, content_type, filename, status)

        def _authenticated(self):
            try:
                jar = SimpleCookie(self.headers.get("Cookie", ""))
                cookie = jar["dem_bot_session"].value if "dem_bot_session" in jar else ""
            except Exception:
                cookie = ""
            return secrets.compare_digest(cookie, access.cookie)

        def _json(self, value, status=200):
            body = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                "script-src 'self'; connect-src 'self'; base-uri 'none'; "
                "form-action 'self'; frame-ancestors 'self'",
            )
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not access.local_request(self) or self.headers.get("Origin") != access.origin:
                return self.send_error(403, "Open the desktop application")
            if not self._authenticated():
                return self.send_error(403, "Open the desktop application")
            if self.headers.get("Transfer-Encoding"):
                return self.send_error(400, "Invalid request body")
            request = urlsplit(self.path)
            prefix = "/desktop/api/"
            method = request.path[len(prefix) :] if request.path.startswith(prefix) else ""
            if not request.path.startswith(prefix):
                return super().do_POST()
            if method not in API_METHODS or request.query or request.fragment:
                return self.send_error(404)
            try:
                length = int(self.headers.get("Content-Length", ""))
                max_length = (
                    1024 * 1024
                    if method in {"save_email_recipients", "save_qc_scan_state"}
                    else 16384
                )
                if method == "import_wms_session":
                    max_length = 128 * 1024
                if method == "arriving":
                    max_length = 3 * 1024 * 1024
                if (
                    not 0 < length <= max_length
                    or self.headers.get("Transfer-Encoding")
                    or self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                    != "application/json"
                ):
                    raise ValueError()
                self.connection.settimeout(10)
                payload = json.loads(self.rfile.read(length))
                if (
                    not isinstance(payload, dict)
                    or set(payload) != {"args"}
                    or not isinstance(payload["args"], list)
                    or len(payload["args"]) > 4
                ):
                    raise ValueError()
            except (ValueError, UnicodeError, OSError):
                return self._json({"ok": False, "error": "Yêu cầu không hợp lệ."}, 400)
            handler = access.api_handler
            if handler is None:
                return self._json({"ok": False, "error": "Bot chưa sẵn sàng."}, 503)
            try:
                result = handler(method, payload["args"])
                if not isinstance(result, dict):
                    raise ValueError()
            except Exception:
                result = {"ok": False, "error": "Chưa hoàn tất thao tác trong bot."}
            return self._json(result)

        def _private_asset(self, body, content_type):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                "script-src 'self'; connect-src 'self'; base-uri 'none'; "
                "form-action 'self'; frame-ancestors 'self'",
            )
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            request = urlsplit(self.path)
            if not access.local_request(self):
                return self.send_error(403, "Open the desktop application")
            if request.path == "/desktop/open":
                surface = access.consume_surface(parse_qs(request.query).get("ticket", [""])[0])
                if surface is None:
                    return self.send_error(403, "Desktop request expired")
                self.send_response(303)
                self.send_header(
                    "Location", {"workbench": "/", "bot": "/?mode=chat", "qc": "/qc"}[surface]
                )
                self.send_header(
                    "Set-Cookie",
                    "dem_bot_session=" + access.cookie + "; Path=/; HttpOnly; SameSite=Strict",
                )
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not self._authenticated():
                return self.send_error(403, "Open the desktop application")
            if request.path in resources:
                name, content_type = resources[request.path]
                try:
                    body = (public_dir / name).read_bytes()
                    if name == "index.html" and request.path in ("/dem-bot", "/qc"):
                        body = body.replace(
                            b"__DEM_WINDOW_TITLE__",
                            html.escape(
                                (
                                    access.qc_window_title
                                    if request.path == "/qc"
                                    else access.bot_window_title
                                ),
                                quote=True,
                            ).encode("utf-8"),
                        )
                    elif name == "index.html":
                        body = body.replace(
                            b"__DEM_WINDOW_TITLE__",
                            html.escape(access.window_title, quote=True).encode("utf-8"),
                        )
                except OSError:
                    return self.send_error(404)
                return self._private_asset(body, content_type)
            if not access.local_request(self) or not self._authenticated():
                return self.send_error(403, "Open the desktop application")
            return super().do_GET()

    return Handler
