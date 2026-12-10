"""Smoke-test the separate DEM workbench and SeaTalk bot pages."""

from pathlib import Path
import shutil
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot.runtime import BotRuntime  # noqa: E402


class OfflineWorker:
    def __init__(self, *_args):
        self.stop_event = threading.Event()
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.stop_event.wait, daemon=True)
        self.thread.start()
        return self

    def stop(self, timeout=5):
        self.stop_event.set()
        self.thread.join(timeout)
        return not self.thread.is_alive()


class OfflineReceiver(OfflineWorker):
    def status(self):
        return {"state": "connected", "detail": "Smoke-test receiver is offline."}


class OfflineServices:
    def __init__(self):
        self.executed_commands = []

    def status(self):
        return {"jobs": [], "trigger": {"enabled": False}}

    def execute(self, text):
        self.executed_commands.append(text)
        return {"ok": True, "message": "Smoke-test command accepted."}


class OfflineDesktopController:
    def __init__(self, runtime):
        self.runtime = runtime
        self.calls = []
        runtime.access.window_title = "DEM Workspace Smoke"
        runtime.access.bot_window_title = "DEM Bot Smoke"
        runtime.access.api_handler = self.dispatch_api

    def status(self):
        result = self.runtime.status()
        result.update(
            connection={"connected": True, "mode": "direct", "detail": "Smoke-test direct API."},
            login={"state": "waiting", "detail": "Smoke-test login state.", "hidden": False},
            wms={
                site: {"connected": False, "can_switch": False, "account": ""}
                for site in ("VNDB", "VNDL")
            },
            wms_check={"state": "idle", "build": "smoke-test", "results": [], "report_file": ""},
        )
        return result

    def login_wms(self):
        self.calls.append("login")
        return {"ok": True, "message": "Smoke-test WMS opened."}

    def connect_wms(self):
        self.calls.append("connect")
        return {"ok": True, "site": "VNDL"}

    def dispatch_api(self, method, args):
        if method == "status":
            return self.status()
        if method == "execute":
            return self.runtime.execute(args[0])
        if method == "set_chat_state":
            return {"ok": True, "open": args[0], "expanded": args[0] and args[1]}
        if method == "login_wms":
            return self.login_wms()
        if method in ("open_workbench", "close_workbench"):
            self.calls.append(method)
            return {"ok": True, "message": "Smoke-test workspace action."}
        if method == "get_email_recipients":
            return {"ok": True, "data": {"recipients": [], "senders": ["test@example.com"]}}
        if method == "quit_bot":
            return {"ok": True, "message": "Smoke-test complete."}
        return {"ok": True, "message": "Smoke-test action accepted."}


def main():
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory(prefix="dem-workbench-smoke-") as temporary:
        root = Path(temporary)
        shutil.copytree(ROOT / "public", root / "public")
        services = OfflineServices()
        runtime = BotRuntime(
            root,
            services_factory=lambda *_args: services,
            worker_factory=OfflineWorker,
            receiver_factory=OfflineReceiver,
        )
        controller = OfflineDesktopController(runtime)
        runtime.start()
        try:
            with sync_playwright() as playwright:
                executable = shutil.which("chromium") or shutil.which("google-chrome")
                options = {"headless": True}
                if executable:
                    options["executable_path"] = executable
                browser = playwright.chromium.launch(**options)
                try:
                    page = browser.new_page(viewport={"width": 720, "height": 850})
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(runtime.access.open_url("bot"), wait_until="networkidle")
                    page.wait_for_function(
                        "document.querySelector('#chat-panel')?.hidden === false"
                    )
                    assert page.title() == "DEM Bot Smoke"
                    assert page.locator("#chat-launcher").is_hidden()
                    assert page.locator("#chat-expand, #chat-clear, #chat-close").count() == 0
                    page.locator("#chat-minimize").click()
                    page.locator("#chat-launcher").wait_for(state="visible")
                    page.locator("#chat-launcher").click()
                    page.locator("#chat-panel").wait_for(state="visible")
                    page.locator("#chat-command-library > summary").click()
                    page.locator('[data-command-template="đối chiếu VNDL"]').click()
                    command_input = page.locator("#command")
                    assert command_input.input_value() == "đối chiếu VNDL"
                    command_input.fill("trạng thái")
                    with page.expect_response(
                        lambda response: "/desktop/api/execute" in response.url
                    ):
                        page.locator("#command-form button[type=submit]").click()
                        assert (
                            page.locator("#command-result .chat-message--user").inner_text()
                            == "trạng thái"
                        )
                        assert services.executed_commands == ["trạng thái"]
                        page.locator("#command-result").get_by_text(
                            "Smoke-test command accepted."
                        ).wait_for()

                    workspace = browser.new_page(viewport={"width": 1200, "height": 850})
                    workspace.on("pageerror", lambda error: errors.append(str(error)))
                    workspace.goto(runtime.access.open_url("workbench"), wait_until="networkidle")
                    workspace.wait_for_function(
                        "document.querySelector('#pageTitle')?.textContent === 'Bảng kiểm kê'"
                    )
                    assert workspace.title() == "DEM Workspace Smoke"
                    assert workspace.locator("#demBotFrame").count() == 0
                    assert workspace.locator("#closeWorkspace").is_visible()
                    assert workspace.locator("#ticketWidget").count() == 0
                    assert workspace.locator("#ticketWidgetToggle").count() == 0
                    assert workspace.locator("#siteVNDL").get_attribute("class") == "selected"
                    workspace.locator("#siteVNDB").click()
                    assert workspace.locator("#siteVNDB").get_attribute("class") == "selected"
                    workspace.locator('[data-view="wms"]').click()
                    assert workspace.locator("#view-wms").is_visible()

                    page.locator("#chat-settings").click()
                    with page.expect_response(
                        lambda response: "/desktop/api/open_workbench" in response.url
                    ):
                        page.locator("#open-workbench").click()
                    assert "open_workbench" in controller.calls
                    with page.expect_response(
                        lambda response: "/desktop/api/login_wms" in response.url
                    ):
                        page.locator("#login").click()
                    page.wait_for_timeout(200)
                    assert "login" in controller.calls
                    workspace.locator("#personalWmsMenu > summary").click()
                    workspace.locator("#personalWmsConnect").click()
                    page.wait_for_timeout(200)
                    assert "connect" in controller.calls
                    with workspace.expect_response(
                        lambda response: "/desktop/api/close_workbench" in response.url
                    ):
                        workspace.locator("#closeWorkspace").click()
                    assert "close_workbench" in controller.calls
                    assert not errors, "\n".join(errors)
                finally:
                    browser.close()
        finally:
            runtime.stop()


if __name__ == "__main__":
    main()
