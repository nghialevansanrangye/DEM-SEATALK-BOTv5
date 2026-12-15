"""Chrome launch arguments and widget ownership do not depend on a live login."""

import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from dem_bot.chrome_window import (
    ChromeLauncher,
    ChromeWidgetWindow,
    WorkArea,
    find_chrome,
    last_used_profile,
    widget_geometry,
)

APP_URL = "http://127.0.0.1:34567/desktop/open?ticket=one-private-ticket"
TITLE = "DEM Workspace - unique-window-id"


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.chrome = self.directory / "Chrome" / "chrome.exe"
        self.chrome.parent.mkdir()
        self.chrome.write_bytes(b"fixture")

    def local_state(self, payload):
        path = self.directory / "Google" / "Chrome" / "User Data" / "Local State"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    def test_user_profile_metadata_is_reused_for_widget(self):
        self.local_state({"profile": {"last_used": "Profile 2"}})
        popen = Mock()
        launcher = ChromeLauncher(
            self.chrome, environ={"LOCALAPPDATA": str(self.directory)}, popen=popen
        )
        launcher.open_app(APP_URL, TITLE, 230, 80, 1000, 800)
        self.assertEqual(launcher.profile_directory, "Profile 2")
        for invocation in popen.call_args_list:
            args, options = invocation.args[0], invocation.kwargs
            self.assertIsInstance(args, list)
            self.assertIn("--profile-directory=Profile 2", args)
            self.assertFalse(options["shell"])
            self.assertFalse(any("user-data-dir" in arg or "debugging" in arg for arg in args))
        self.assertIn("--app=" + APP_URL, popen.call_args_list[0].args[0])
        self.assertNotIn("--kiosk", popen.call_args_list[0].args[0])
        self.assertFalse(any(
            arg.startswith(("--window-size", "--window-position"))
            for arg in popen.call_args_list[0].args[0]
        ))

    def test_profile_paths_and_malformed_metadata_never_select_an_arbitrary_directory(self):
        for value in ("../Other", "--remote-debugging-port=9222", "Guest Profile", None, 7):
            with self.subTest(value=value):
                self.local_state({"profile": {"last_used": value}})
                self.assertIsNone(last_used_profile(self.directory))
        self.local_state({"profile": []})
        self.assertIsNone(last_used_profile(self.directory))
        with self.assertRaises(ValueError):
            ChromeLauncher(self.chrome, profile_directory="../Other")

    def test_find_chrome_uses_installed_executable_without_searching_cookie_files(self):
        installed = self.directory / "Google" / "Chrome" / "Application" / "chrome.exe"
        installed.parent.mkdir(parents=True)
        installed.write_bytes(b"fixture")
        with patch("dem_bot.chrome_window.shutil.which", return_value=None):
            self.assertEqual(find_chrome({"LOCALAPPDATA": str(self.directory)}), installed)
            self.assertEqual(find_chrome({"ProgramFiles": str(self.directory)}), installed)
        with self.assertRaisesRegex(ValueError, "Google Chrome"):
            ChromeLauncher(self.directory / "untrusted.cmd")

    def test_widget_url_is_private_loopback_and_arguments_are_not_a_shell_command(self):
        popen = Mock()
        launcher = ChromeLauncher(self.chrome, popen=popen, environ={})
        for url in (
            "https://example.com/desktop/open",
            "http://localhost:34567/desktop/open",
            "http://127.0.0.1:0/desktop/open",
            APP_URL + "#fragment",
            "http://user:password@127.0.0.1:34567/desktop/open",
            "http://127.0.0.1:34567/elsewhere",
            APP_URL + "\nInjected",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                launcher.open_app(url, TITLE, 230, 80, 1, 1)
        popen.assert_not_called()
        launcher.open_app(APP_URL + "$(literal)", TITLE, 230, 80, 1, 1)
        self.assertIn("--app=" + APP_URL + "$(literal)", popen.call_args.args[0])
        self.assertFalse(popen.call_args.kwargs["shell"])

    def test_launch_failure_does_not_echo_private_bootstrap_ticket(self):
        launcher = ChromeLauncher(self.chrome, popen=Mock(side_effect=OSError(APP_URL)), environ={})
        with self.assertRaises(ValueError) as error:
            launcher.open_app(APP_URL, TITLE, 230, 80, 1, 1)
        self.assertNotIn("private-ticket", str(error.exception))


class GeometryTests(unittest.TestCase):
    def test_sizes_stay_inside_work_area_including_small_or_offset_monitors(self):
        for area in (
            WorkArea(0, 0, 1920, 1040),
            WorkArea(-1920, 0, 0, 1040),
            WorkArea(4, 7, 324, 307),
        ):
            for opened, expanded in ((False, False), (True, False), (True, True)):
                with self.subTest(area=area, opened=opened, expanded=expanded):
                    geometry = widget_geometry(area, opened, expanded)
                    self.assertGreaterEqual(geometry.x, area.left)
                    self.assertGreaterEqual(geometry.y, area.top)
                    self.assertLessEqual(geometry.x + geometry.width, area.right)
                    self.assertLessEqual(geometry.y + geometry.height, area.bottom)
        area = WorkArea(0, 0, 1920, 1040)
        self.assertEqual(
            widget_geometry(area).as_dict(), {"x": 1844, "y": 964, "width": 64, "height": 64}
        )
        self.assertEqual(widget_geometry(area, True).width, 480)
        expanded = widget_geometry(area, True, True)
        self.assertEqual(expanded.as_dict(), {"x": 28, "y": 28, "width": 1864, "height": 984})
        self.assertEqual(widget_geometry(WorkArea(0, 0, 5, 5)).width, 1)

    def test_invalid_states_are_not_interpreted_as_window_commands(self):
        with self.assertRaises(ValueError):
            widget_geometry(WorkArea(0, 0, 800, 600), "yes")
        with self.assertRaises(ValueError):
            widget_geometry(WorkArea(0, 0, 0, 0))


class NativeWindow:
    def __init__(self):
        self.ready = True
        self.alive = True
        self.title = TITLE
        self.bound = threading.Event()
        self.placements = []
        self.z_orders = []
        self.closed = []
        self.focused = []
        self.hidden = []
        self.has_native_frame = False

    def work_area(self):
        return WorkArea(0, 0, 1920, 1040)

    def find_window(self, title):
        return 41 if self.ready and self.owns_window(41, title) else None

    def owns_window(self, hwnd, title):
        return hwnd == 41 and self.alive and title == self.title

    def place(self, hwnd, title, geometry, collapsed):
        if not self.owns_window(hwnd, title):
            return False
        self.placements.append((hwnd, title, geometry, collapsed))
        self.z_orders.append("normal")
        self.has_native_frame = False
        self.bound.set()
        return True

    def is_borderless(self, hwnd, title):
        return self.owns_window(hwnd, title) and not self.has_native_frame

    def focus(self, hwnd, title):
        if self.owns_window(hwnd, title):
            self.focused.append(hwnd)

    def hide(self, hwnd, title):
        if self.owns_window(hwnd, title):
            self.hidden.append(hwnd)

    def close(self, hwnd, title):
        if self.owns_window(hwnd, title):
            self.closed.append(hwnd)
            self.alive = False


class WidgetWindowTests(unittest.TestCase):
    def test_focus_keeps_desktop_visible_and_running(self):
        widget = self.make_window()
        widget.start()
        self.assertTrue(self.native.bound.wait(1))
        widget.focus()
        self.assertEqual(self.native.focused, [41])
        self.assertEqual(self.native.hidden, [])
        self.assertFalse(hasattr(widget, "hide"))
        self.assertTrue(widget.running)

    def make_window(self, **options):
        self.native = NativeWindow()
        self.launcher = Mock()
        self.closed = threading.Event()
        self.widget = ChromeWidgetWindow(
            APP_URL,
            self.launcher,
            TITLE,
            self.closed.set,
            native=self.native,
            poll_interval=0.005,
            startup_timeout=0.2,
            **options,
        )
        self.addCleanup(self.widget.stop)
        return self.widget

    def test_one_app_window_expands_collapses_and_stop_never_terminates_chrome_process(self):
        widget = self.make_window()
        widget.start()
        widget.start()
        self.assertTrue(self.native.bound.wait(1))
        self.launcher.open_app.assert_called_once_with(APP_URL, TITLE, 480, 760, 1428, 268)
        self.assertTrue(widget.running)
        self.assertEqual(widget.set_state(True)["width"], 480)
        self.assertEqual(self.native.z_orders[-1], "normal")
        self.assertEqual(widget.set_state(True, True)["width"], 1864)
        self.assertEqual(self.native.z_orders[-1], "normal")
        result = widget.set_state(False, True)
        self.assertEqual(result["width"], 480)
        self.assertEqual(result["height"], 760)
        self.assertEqual(self.native.z_orders[-1], "normal")
        self.assertFalse(result["expanded"])
        widget.focus()
        self.assertEqual(self.native.focused, [41])
        widget.stop()
        widget.stop()
        self.assertEqual(self.native.closed, [41])
        self.launcher.open_app.return_value.terminate.assert_not_called()
        self.assertFalse(widget.running)
        self.assertFalse(self.closed.is_set())

    def test_state_requested_before_title_is_found_is_applied_after_loading(self):
        widget = self.make_window()
        self.native.ready = False
        widget.start()
        widget.set_state(True)
        self.native.ready = True
        self.assertTrue(self.native.bound.wait(1))
        self.assertEqual(self.native.placements[-1][2].width, 480)
        self.assertFalse(self.native.placements[-1][3])

    def test_native_frame_changes_are_left_to_chrome(self):
        widget = self.make_window()
        widget.start()
        self.assertTrue(self.native.bound.wait(1))
        initial_placements = len(self.native.placements)
        self.native.has_native_frame = True
        deadline = time.monotonic() + 1
        while len(self.native.placements) == initial_placements and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(len(self.native.placements), initial_placements)
        self.assertTrue(self.native.has_native_frame)

    def test_user_closure_notifies_controller_without_closing_a_foreign_reused_handle(self):
        widget = self.make_window()
        widget.start()
        self.assertTrue(self.native.bound.wait(1))
        self.native.title = "User's ordinary Chrome window"
        self.assertTrue(widget.wait(1))
        self.assertTrue(self.closed.wait(1))
        widget.stop()
        self.assertEqual(self.native.closed, [])

    def test_stop_cancels_startup_wait_without_leaving_a_background_watcher(self):
        widget = self.make_window()
        self.native.ready = False
        widget.start()
        started = time.monotonic()
        widget.stop()
        self.assertLess(time.monotonic() - started, 1)
        self.assertFalse(widget._thread.is_alive())
        self.assertFalse(self.closed.is_set())
        self.assertEqual(self.native.closed, [])

    def test_native_failure_has_fixed_diagnostic_and_one_close_notification(self):
        widget = self.make_window()
        self.native.place = Mock(side_effect=RuntimeError("SECRET_BOOTSTRAP_TICKET"))
        widget.start()
        self.assertTrue(widget.wait(1))
        self.assertTrue(self.closed.wait(1))
        self.assertNotIn("SECRET", widget.error)
        self.assertFalse(widget.running)


if __name__ == "__main__":
    unittest.main()
