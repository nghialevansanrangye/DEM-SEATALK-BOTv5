import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from dem_bot import mail_report
from dem_bot.desktop import DesktopController, run_desktop
from dem_bot.local_ui import DesktopAccess


class FakeWidget:
    def __init__(self, url, launcher=None, title=None, on_closed=None):
        self.url = url
        self.launcher = launcher
        self.title = title
        self.on_closed = on_closed
        self.started = self.stopped = self.focused = False
        self.states = []
        self.error = ""
        self.waited = False

    def start(self):
        self.started = True
        return self

    def set_state(self, opened, expanded=False):
        self.states.append((opened, expanded))
        return {
            "ok": True,
            "open": opened,
            "expanded": expanded if opened else False,
            "x": 1,
            "y": 2,
            "width": 720 if expanded else (480 if opened else 64),
            "height": 850 if expanded else (760 if opened else 64),
        }

    def focus(self):
        self.focused = True

    def stop(self):
        self.stopped = True

    def wait(self, timeout=None):
        self.waited = True
        return True


class ShellTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        access = DesktopAccess()
        access.origin = "http://127.0.0.1:23456"
        self.runtime = SimpleNamespace(
            data_dir=self.directory,
            owner="local-bot",
            max_bytes=1024,
            access=access,
            start=Mock(),
            stop=Mock(),
            status=Mock(
                return_value={
                    "ok": True,
                    "wms": {
                        site: {"connected": True, "can_switch": True, "account": "opaque"}
                        for site in ("VNDB", "VNDL")
                    },
                }
            ),
            execute=Mock(return_value={"ok": True, "message": "done"}),
        )
        self.launcher = SimpleNamespace(open_wms=Mock(), open_extensions=Mock(), open_folder=Mock())
        self.controller = DesktopController(
            self.runtime,
            self.launcher,
            window_factory=FakeWidget,
        )

    def tearDown(self):
        self.controller.stop()

    def create_ui(self):
        return self.controller.create_ui()

    def test_controller_exposes_only_allowlisted_local_api(self):
        self.assertEqual(self.runtime.access.api_handler, self.controller.dispatch_api)
        self.assertRegex(self.runtime.access.window_title, r"^DEM Workspace - [0-9a-f]{12}$")
        self.assertRegex(self.runtime.access.bot_window_title, r"^DEM Bot - [0-9a-f]{12}$")
        self.assertEqual(
            self.controller.dispatch_api("missing", []),
            {"ok": False, "error": "Thao tác không hợp lệ."},
        )
        self.assertFalse(self.controller.dispatch_api("execute", "check gap")["ok"])
        self.assertTrue(self.controller.dispatch_api("execute", ["check gap"])["ok"])
        self.runtime.execute.assert_called_once_with("check gap")

    def test_controller_exposes_email_recipient_settings_api(self):
        with patch("dem_bot.desktop.mail_report.get_recipients") as get_recipients:
            get_recipients.return_value = {"ok": True, "data": {"recipients": []}}
            result = self.controller.dispatch_api("get_email_recipients", [])
        get_recipients.assert_called_once_with(self.directory)
        self.assertEqual(result, {"ok": True, "data": {"recipients": []}})

        with patch("dem_bot.desktop.mail_report.save_recipients") as save_recipients:
            save_recipients.return_value = {"ok": True, "message": "Đã lưu."}
            result = self.controller.dispatch_api("save_email_recipients", [["team@example.com"]])
        save_recipients.assert_called_once_with(self.directory, ["team@example.com"])
        self.assertEqual(result, {"ok": True, "message": "Đã lưu."})

        with patch(
            "dem_bot.desktop.mail_report.save_recipients",
            side_effect=mail_report.MailReportError("Email không hợp lệ."),
        ):
            result = self.controller.dispatch_api("save_email_recipients", [["bad"]])
        self.assertEqual(result, {"ok": False, "message": "Email không hợp lệ."})

    def test_bot_is_the_only_window_opened_at_startup(self):
        widget = self.create_ui()
        self.assertTrue(widget.started)
        self.assertEqual(widget.launcher, self.launcher)
        self.assertEqual(widget.title, self.runtime.access.window_title)
        self.assertRegex(
            widget.url,
            r"^http://127\.0\.0\.1:23456/desktop/open\?ticket=[A-Za-z0-9_-]+$",
        )
        self.assertEqual(widget.states, [(True, True)])
        self.assertEqual(widget.on_closed, self.controller.stop)
        self.assertIsNone(self.controller.main_window)

    def test_workbench_reuses_unified_window(self):
        window = self.create_ui()
        self.assertTrue(self.controller.open_workbench()["ok"])
        self.assertTrue(window.focused)
        self.assertIsNone(self.controller.main_window)
        self.assertIs(self.controller.bot_window, window)

    def test_close_workspace_stops_application(self):
        window = self.create_ui()
        with patch("dem_bot.desktop.threading.Timer") as timer:
            self.assertTrue(self.controller.close_workbench()["ok"])
        timer.assert_called_once_with(0.1, self.controller.stop)
        timer.return_value.start.assert_called_once_with()
        timer.call_args.args[1]()
        self.assertTrue(window.stopped)
        self.runtime.stop.assert_called_once_with()

    def test_native_close_stops_runtime_and_cannot_reopen(self):
        window = self.create_ui()
        window.on_closed()
        self.assertTrue(self.controller.closed)
        self.assertTrue(window.stopped)
        self.assertFalse(self.controller.open_workbench()["ok"])
        self.runtime.stop.assert_called_once_with()

    def test_open_report_accepts_only_owned_regular_csv(self):
        reports = self.directory / "reports"
        reports.mkdir()
        filename = "VNDB-VNDL-" + "a" * 32 + ".csv"
        report = reports / filename
        report.write_text("SKU,Location,Qty file,Qty WMS", encoding="utf-8")
        with patch("dem_bot.desktop.os.startfile", create=True) as opener:
            self.assertTrue(self.controller.open_report(filename)["ok"])
            opener.assert_called_once_with(str(report.resolve()))
            for invalid in ("../" + filename, "report.csv", filename + ".exe", None):
                self.assertFalse(self.controller.open_report(invalid)["ok"])
        report.unlink()
        outside = self.directory / "outside.csv"
        outside.write_text("outside", encoding="utf-8")
        try:
            report.symlink_to(outside)
        except OSError:
            return
        with patch("dem_bot.desktop.os.startfile", create=True) as opener:
            self.assertFalse(self.controller.open_report(filename)["ok"])
            opener.assert_not_called()

    def test_run_desktop_waits_for_bot_window_and_always_stops(self):
        controller = Mock()
        controller.start.return_value = controller
        controller.bot_window.error = ""
        with patch("dem_bot.desktop.DesktopController", return_value=controller):
            run_desktop(self.runtime, self.launcher)
        controller.start.assert_called_once_with()
        controller.bot_window.wait.assert_called_once_with()
        controller.stop.assert_called_once_with()

    def test_dispatch_hides_private_exceptions(self):
        self.runtime.execute.side_effect = RuntimeError("PRIVATE COOKIE secret")
        result = self.controller.dispatch_api("execute", ["check gap"])
        self.assertFalse(result["ok"])
        self.assertNotIn("PRIVATE", str(result))


if __name__ == "__main__":
    unittest.main()
