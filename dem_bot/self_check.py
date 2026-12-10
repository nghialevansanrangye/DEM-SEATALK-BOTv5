"""Offline release smoke check using disposable data and no WMS or messaging calls."""

import json
import tempfile
from pathlib import Path
from http.cookiejar import CookieJar
from urllib.request import build_opener, HTTPCookieProcessor


def run(output):
    from . import runtime, local_ui
    from .desktop import ROOT, DesktopController

    result = {"ok": False}
    try:
        from scripts.setup_sheet import configure

        assert callable(configure)  # Verify the packaged setup entry point exists.
        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_config(
            {
                "installed": {
                    "client_id": "offline-test",
                    "client_secret": "offline-test",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "redirect_uris": ["http://localhost"],
                }
            },
            ["https://www.googleapis.com/auth/spreadsheets.readonly"],
        )
        flow.redirect_uri = "http://localhost:12345/"
        assert flow.authorization_url()[0].startswith("https://accounts.google.com/")
        from .google_client import bundled_client

        if bundled_client().is_file():
            client = json.loads(bundled_client().read_text(encoding="utf-8"))
            assert set(client) == {"installed"}
            assert not ({"token", "refresh_token", "password"} & set(client["installed"]))
            InstalledAppFlow.from_client_config(
                client, ["https://www.googleapis.com/auth/spreadsheets.readonly"]
            )
        with tempfile.TemporaryDirectory(prefix="dem-self-check-") as folder:
            runtime.data_directory = local_ui.data_directory = lambda root: Path(folder) / "data"
            app = runtime.BotRuntime(ROOT)
            controller = DesktopController(app)
            try:
                app.start()
                browser = build_opener(HTTPCookieProcessor(CookieJar()))
                with browser.open(app.access.open_url("bot")) as response:
                    page = response.read()
                assert b"chat-mode.js" in page and b"app-settings.js" in page
                from dem_tool.assets import PUBLIC_ASSETS

                for asset in sorted(PUBLIC_ASSETS):
                    with browser.open(app.origin + "/" + asset) as response:
                        assert response.status == 200 and response.read()
                with browser.open(
                    app.origin + "/api/monthly-ledger?site=VNDL&period=2026-12"
                ) as response:
                    assert json.load(response)["site"] == "VNDL"
                assert app.execute("trợ giúp")["ok"]
                assert not controller.dispatch_api("mail_threads", ["invalid", {}])["ok"]
                from .commands import default_registry
                from .application import VERSION

                assert (
                    default_registry().parse("tìm luồng mail 09/12/2026").command_id
                    == "email.threads"
                )
                result = {
                    "ok": True,
                    "version": VERSION,
                    "checks": ["startup", "private UI", "assets", "commands", "shutdown"],
                }
            finally:
                controller.stop()
    except Exception as error:
        result = {"ok": False, "error_type": type(error).__name__, "message": str(error)}
    Path(output).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
