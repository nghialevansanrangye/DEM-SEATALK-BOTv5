import tempfile
from contextlib import nullcontext
import threading
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from dem_bot.desktop import DesktopController
from dem_bot import wms_sessions
from dem_bot.local_ui import DesktopAccess
from tests.test_shell import FakeWidget


class DirectDesktopTests(unittest.TestCase):
    def test_browser_login_runs_once_in_background_and_installs_both_sites(self):
        entered, release = threading.Event(), threading.Event()
        payload = {"warehouse_sessions": {"VNDL": {}, "VNDB": {}}}

        def login(_directory, *, stop_event, progress):
            progress("Đang xác nhận VNDB.")
            entered.set()
            self.assertTrue(release.wait(2))
            self.assertFalse(stop_event.is_set())
            return payload

        def connect():
            self.assertEqual(self.controller._consume_login(), payload)
            return {"site": "VNDL"}

        self.transport.connect.side_effect = connect
        self.transport._site_transports = {"VNDL": Mock(), "VNDB": Mock()}
        with patch("dem_bot.wms_login.login", side_effect=login) as broker:
            result = self.controller.login_wms()
            self.assertTrue(result["ok"])
            self.assertTrue(entered.wait(2))
            state = self.controller.status()
            self.assertTrue(state["connection"]["browser_open"])
            self.assertEqual(state["connection"]["cookie_source"], "login")
            self.assertEqual(state["login"]["detail"], "Đang xác nhận VNDB.")
            self.assertTrue(self.controller.login_wms()["ok"])
            try:
                broker.assert_called_once()
                self.transport.connect.assert_not_called()
            finally:
                release.set()
                self.controller._browser_login_thread.join(2)
        self.assertIs(self.controller._transport, self.transport)
        self.assertEqual(self.controller.status()["login"]["state"], "connected")
        self.assertFalse(self.controller.status()["connection"]["browser_open"])

    def test_logout_cancels_login_and_late_result_does_not_restore_session(self):
        entered, release = threading.Event(), threading.Event()
        cancellation = []

        def login(_directory, *, stop_event, progress):
            cancellation.append(stop_event)
            entered.set()
            self.assertTrue(release.wait(2))
            progress("Không được thay đổi trạng thái đã đăng xuất.")
            return {"warehouse_sessions": {"VNDL": {}, "VNDB": {}}}

        self.controller._session_store = Mock()
        with patch("dem_bot.wms_login.login", side_effect=login):
            self.controller.login_wms()
            self.assertTrue(entered.wait(2))
            try:
                self.assertTrue(self.controller.logout_wms()["ok"])
                self.assertTrue(cancellation[0].is_set())
            finally:
                release.set()
                self.controller._browser_login_thread.join(2)
        self.transport.connect.assert_not_called()
        self.controller._session_store.save.assert_not_called()
        self.assertIsNone(self.controller._login_config)
        self.assertIsNone(self.controller._transport)
        self.assertIn("Đã đăng xuất", self.controller.status()["login"]["detail"])

    def test_stop_cancels_browser_login_and_drops_late_result(self):
        entered, release = threading.Event(), threading.Event()
        cancellation = []

        def login(_directory, *, stop_event, progress):
            cancellation.append(stop_event)
            entered.set()
            self.assertTrue(release.wait(2))
            return {"warehouse_sessions": {"VNDL": {}, "VNDB": {}}}

        with patch("dem_bot.wms_login.login", side_effect=login):
            self.controller.login_wms()
            self.assertTrue(entered.wait(2))
            try:
                self.controller.stop()
                self.assertTrue(cancellation[0].is_set())
            finally:
                release.set()
                self.controller._browser_login_thread.join(2)
        self.transport.connect.assert_not_called()
        self.assertIsNone(self.controller._transport)

    def test_cancel_during_api_confirmation_does_not_commit_or_save_candidate(self):
        entered, release = threading.Event(), threading.Event()
        self.controller._session_store = Mock()

        def connect():
            self.controller._consume_login()
            entered.set()
            self.assertTrue(release.wait(2))
            return {"site": "VNDL"}

        self.transport.connect.side_effect = connect
        with patch("dem_bot.wms_login.login", return_value={"warehouse_sessions": {"VNDL": {}}}):
            self.controller.login_wms()
            self.assertTrue(entered.wait(2))
            try:
                self.assertFalse(self.controller.logout_wms()["ok"])
            finally:
                release.set()
                self.controller._browser_login_thread.join(2)
        self.transport.checkpoint.assert_not_called()
        self.transport.close.assert_called_once()
        self.controller._session_store.save.assert_not_called()
        self.assertIsNone(self.controller._transport)
        self.assertIsNone(self.controller._login_config)

    def test_new_login_waits_for_active_api_operation_without_replacing_it(self):
        previous = Mock(ready=True)
        previous.lock = Mock()
        previous.lock.acquire.return_value = False
        self.controller._transport = previous
        reached = threading.Event()

        def login(_directory, *, stop_event, progress):
            reached.set()
            return {"warehouse_sessions": {"VNDL": {}, "VNDB": {}}}

        with patch("dem_bot.wms_login.login", side_effect=login):
            self.controller.login_wms()
            self.assertTrue(reached.wait(2))
            try:
                self.assertIs(self.controller._transport, previous)
                previous.close.assert_not_called()
                self.transport.connect.assert_not_called()
            finally:
                self.controller._cancel_browser_login()
                self.controller._browser_login_thread.join(2)

    def test_browser_failure_keeps_working_session_and_sanitizes_error(self):
        previous = Mock(ready=True)
        self.controller._transport = previous
        with patch("dem_bot.wms_login.login", side_effect=RuntimeError("SECRET cookie")):
            self.assertTrue(self.controller.login_wms()["ok"])
            self.controller._browser_login_thread.join(2)
        self.assertIs(self.controller._transport, previous)
        previous.close.assert_not_called()
        self.assertNotIn("SECRET", str(self.controller.status()))
        self.assertIn("Đăng nhập WMS", self.controller._login_detail)

    def test_login_progress_is_visible_when_one_site_is_already_connected(self):
        previous = Mock(ready=True)
        previous._site_transports = {"VNDL": Mock()}
        previous.allowed = {"VNDL", "VNDB"}
        self.controller._transport = previous
        entered, release = threading.Event(), threading.Event()

        def login(_directory, *, stop_event, progress):
            progress("Đang xác nhận VNDB.")
            entered.set()
            release.wait(2)
            raise RuntimeError("cancelled")

        with patch("dem_bot.wms_login.login", side_effect=login):
            self.controller.login_wms()
            self.assertTrue(entered.wait(2))
            try:
                state = self.controller.status()
                self.assertEqual(state["login"]["state"], "opening")
                self.assertEqual(state["login"]["detail"], "Đang xác nhận VNDB.")
            finally:
                release.set()
                self.controller._browser_login_thread.join(2)

    def test_saved_session_restored_without_new_curl(self):
        self.controller._login_config = None
        saved = {"version": 1}
        self.controller._session_store = Mock()
        self.controller._session_store.load.return_value = saved
        self.transport.restore.return_value = {"site": "VNDB"}
        self.assertTrue(self.controller.connect_wms(wait=True, only_if_missing=True)["ok"])
        self.transport.restore.assert_called_once_with(saved)
        self.transport.connect.assert_not_called()

    def test_registration_failure_restores_previous_registry_and_keeps_saved_session(self):
        previous = Mock(ready=True, lock=threading.RLock())
        previous._site_transports = {"VNDL": Mock(), "VNDB": Mock()}
        self.controller._transport = previous
        self.controller._session_store = Mock()
        registry = {"sites": previous._site_transports, "coordinator": previous}

        def connect():
            registry["sites"] = {"VNDL": self.transport}
            return {"site": "VNDL"}

        def register(_owner, candidate):
            if candidate is self.transport:
                raise ValueError("Could not commit candidate")
            registry["coordinator"] = candidate

        def restore_sites(_owner, children, _agent):
            registry["sites"] = children

        self.transport.connect.side_effect = connect
        self.transport.checkpoint.side_effect = lambda: self.transport.remember({"new": "session"})
        with (
            patch("dem_bot.desktop.wms_sessions.register_warehouse_session", side_effect=register),
            patch(
                "dem_bot.desktop.wms_sessions.connect_verified_desktops", side_effect=restore_sites
            ),
        ):
            result = self.controller.connect_wms()
        self.assertFalse(result["ok"])
        self.assertIs(self.controller._transport, previous)
        self.assertIs(registry["coordinator"], previous)
        self.assertIs(registry["sites"], previous._site_transports)
        self.assertIn("Chưa kết nối được phiên mới", self.controller.status()["login"]["detail"])
        previous.close.assert_not_called()
        self.transport.close.assert_called_once()
        self.transport.checkpoint.assert_not_called()
        self.controller._session_store.save.assert_not_called()
        self.controller._session_store.clear.assert_not_called()

    def test_browser_bundle_rejects_partial_reprobe_without_replacing_previous(self):
        previous = Mock(ready=True, lock=threading.RLock())
        previous._site_transports = {"VNDL": Mock(), "VNDB": Mock()}
        self.controller._transport = previous
        self.controller._session_store = Mock()
        self.controller._login_config = {"warehouse_sessions": {"VNDL": {}, "VNDB": {}}}
        self.transport._site_transports = {"VNDB": Mock()}
        self.transport.connect.return_value = {"site": "VNDB"}
        attempt = (self.controller._login_generation, threading.Event())
        with (
            patch("dem_bot.desktop.wms_sessions.connect_verified_desktops") as restore,
            patch("dem_bot.desktop.wms_sessions.register_warehouse_session") as register,
        ):
            result = self.controller.connect_wms(login_attempt=attempt)
        self.assertFalse(result["ok"])
        self.assertIs(self.controller._transport, previous)
        previous.close.assert_not_called()
        self.transport.close.assert_called_once()
        self.transport.checkpoint.assert_not_called()
        self.controller._session_store.save.assert_not_called()
        restore.assert_called_once_with(
            self.runtime.owner, previous._site_transports, "DEM-Direct-API"
        )
        register.assert_called_once_with(self.runtime.owner, previous)

    def test_manual_and_saved_session_still_allow_one_verified_warehouse(self):
        for source in ("manual", "saved"):
            with self.subTest(source=source):
                self.controller._transport = None
                self.controller._login_config = {"nonce": "test"} if source == "manual" else None
                self.controller._session_store = Mock()
                self.controller._session_store.load.return_value = {"version": 1}
                self.transport._site_transports = {"VNDB": Mock()}
                self.transport.connect.return_value = {"site": "VNDB"}
                self.transport.restore.return_value = {"site": "VNDB"}
                with patch("dem_bot.desktop.wms_sessions.register_warehouse_session"):
                    result = self.controller.connect_wms()
                self.assertTrue(result["ok"])
                self.assertEqual(result["connected_sites"], ["VNDB"])
                self.assertIn("Chưa xác nhận VNDL", result["message"])

    def test_expired_saved_session_requests_login_without_deleting_store(self):
        from urllib.error import HTTPError

        self.controller._login_config = None
        self.controller._session_store = Mock()
        self.controller._session_store.load.return_value = {"version": 1}
        self.transport.restore.side_effect = HTTPError(
            "https://wms.ssc.shopee.vn", 401, "private", {}, None
        )
        with patch.object(self.controller, "_session_notice") as notice:
            result = self.controller.connect_wms(wait=True, only_if_missing=True)
        self.assertEqual(result["code"], "login_required")
        self.assertIn("Đăng nhập WMS", result["error"])
        notice.assert_called_once_with("login_required")
        self.controller._session_store.clear.assert_not_called()

    def test_manual_import_failure_retains_previous_and_browser(self):
        previous = Mock(ready=True)
        previous.lock = threading.RLock()
        self.controller._transport = previous
        self.transport.connect.side_effect = ValueError("private")
        from tests.test_wms_manual import COOKIE

        result = self.controller.import_wms_session(COOKIE)
        self.assertFalse(result["ok"])
        self.assertIs(self.controller._transport, previous)
        previous.close.assert_not_called()

    def test_manual_import_does_not_replace_transport_during_active_operation(self):
        previous = Mock(ready=True)
        previous.lock = Mock()
        previous.lock.acquire.return_value = False
        self.controller._transport = previous
        from tests.test_wms_manual import COOKIE

        result = self.controller.import_wms_session(COOKIE)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "connection_busy")
        self.assertIs(self.controller._transport, previous)
        previous.close.assert_not_called()
        self.transport.connect.assert_not_called()

    def test_failed_replacement_does_not_close_working_connection(self):
        previous = Mock(ready=True)
        previous.lock = threading.RLock()
        self.controller._transport = previous
        self.transport.connect.side_effect = ValueError("private remote error")
        result = self.controller.connect_wms()
        self.assertFalse(result["ok"])
        self.assertIs(self.controller._transport, previous)
        self.assertEqual(self.controller._login_state, "connected")
        previous.close.assert_not_called()
        self.transport.close.assert_called_once()
        self.assertNotIn("private remote", str(result))

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.access = DesktopAccess()
        self.access.origin = "http://127.0.0.1:23456"
        self.runtime = SimpleNamespace(
            data_dir=Path(directory.name),
            owner="test-owner",
            max_bytes=10000,
            access=self.access,
            start=Mock(),
            stop=Mock(),
            execute=Mock(),
            status=Mock(return_value={"wms": {}}),
        )
        self.transport = Mock()
        self.transport.lock = threading.RLock()
        self.transport.ready = True
        self.transport.connect.return_value = {"site": "VNDL"}
        self.launcher = Mock()
        self.controller = DesktopController(
            self.runtime,
            self.launcher,
            window_factory=FakeWidget,
            transport_factory=Mock(return_value=self.transport),
        )
        self.controller._login_config = {"nonce": "test-nonce"}
        self.addCleanup(self.controller.stop)
        self.addCleanup(wms_sessions.unregister_warehouse_session, self.runtime.owner)

    def test_command_without_session_logs_in_then_runs(self):
        wms_sessions.register_session_initializer(self.runtime.owner, self.controller.ensure_wms)
        self.transport.scope.side_effect = lambda site: nullcontext()
        token = wms_sessions.request_owner.set(self.runtime.owner)
        self.addCleanup(wms_sessions.request_owner.reset, token)
        for site in ("VNDB", "VNDL"):
            with wms_sessions.warehouse_scope(site):
                self.assertIs(self.controller._transport, self.transport)
        self.transport.connect.assert_called_once()
        self.assertEqual(self.transport.scope.call_count, 2)

    def test_failed_command_login_does_not_run_and_next_command_retries(self):
        wms_sessions.register_session_initializer(self.runtime.owner, self.controller.ensure_wms)
        self.transport.scope.side_effect = lambda site: nullcontext()
        self.transport.connect.side_effect = [ValueError("SECRET"), {"site": "VNDL"}]
        token = wms_sessions.request_owner.set(self.runtime.owner)
        self.addCleanup(wms_sessions.request_owner.reset, token)
        with self.assertRaisesRegex(ValueError, "Bot chưa tự lấy được phiên"):
            with wms_sessions.warehouse_scope("VNDL"):
                self.fail("Command must not run without login")
        with wms_sessions.warehouse_scope("VNDL"):
            self.assertIs(self.controller._transport, self.transport)
        self.assertEqual(self.transport.connect.call_count, 2)

    def test_initializer_is_owner_scoped(self):
        wms_sessions.register_session_initializer(self.runtime.owner, self.controller.ensure_wms)
        token = wms_sessions.request_owner.set("another-owner")
        self.addCleanup(wms_sessions.request_owner.reset, token)
        with wms_sessions.warehouse_scope("VNDL"):
            pass
        self.transport.connect.assert_not_called()

    def test_command_waits_for_login_already_running(self):
        entered, release, completed = threading.Event(), threading.Event(), threading.Event()
        errors = []

        def login():
            entered.set()
            self.assertTrue(release.wait(2))
            return {"site": "VNDL"}

        def command():
            try:
                self.controller.ensure_wms()
            except Exception as error:
                errors.append(error)
            finally:
                completed.set()

        self.transport.connect.side_effect = login
        background = threading.Thread(target=self.controller.connect_wms)
        background.start()
        self.assertTrue(entered.wait(2))
        worker = threading.Thread(target=command)
        worker.start()
        try:
            self.assertFalse(completed.wait(0.05))
        finally:
            release.set()
            background.join(2)
            worker.join(2)
        self.assertTrue(completed.is_set())
        self.assertEqual(errors, [])
        self.transport.connect.assert_called_once()

    def test_start_restores_chat_without_extension_or_wms_tab(self):
        self.controller._login_config = None
        with patch("dem_bot.desktop.wms_sessions.register_warehouse_session") as register:
            self.controller.start()
            self.controller._stop.set()
            self.controller._connection_thread.join(2)
        self.assertTrue(self.controller.bot_window.started)
        self.assertIsNone(self.controller.main_window)
        self.assertEqual(self.controller.bot_window.states, [(True, True)])
        self.transport.connect.assert_not_called()
        register.assert_not_called()
        self.launcher.open_wms.assert_not_called()
        self.launcher.open_extensions.assert_not_called()
        self.assertFalse(hasattr(self.controller, "bridge"))

    def test_saved_session_restores_without_browser_or_nonce(self):
        self.controller._login_config = None
        self.controller._session_store = Mock()
        saved = {"version": 1}
        self.controller._session_store.load.return_value = saved
        self.transport.restore.return_value = {"site": "VNDL"}
        self.assertTrue(self.controller.connect_wms()["ok"])
        self.transport.restore.assert_called_once_with(saved)
        self.transport.connect.assert_not_called()
        self.assertTrue(self.controller.logout_wms()["ok"])
        self.controller._session_store.clear.assert_called_once()

    def test_failed_login_keeps_chat_and_workspace_available(self):
        self.transport.connect.side_effect = ValueError("SECRET cookie")
        self.controller.start()
        self.controller._stop.set()
        self.controller._connection_thread.join(2)
        self.controller.connect_wms()
        self.assertTrue(self.controller.bot_window.started)
        self.assertTrue(self.controller.open_workbench()["ok"])
        self.assertEqual(self.controller.status()["login"]["state"], "error")
        self.assertNotIn("SECRET", str(self.controller.status()))
        self.runtime.stop.assert_not_called()

    def test_manual_reconnect_and_check_use_direct_session(self):
        from tests.test_wms_manual import COOKIE

        with patch("dem_bot.desktop.wms_sessions.register_warehouse_session"):
            self.assertTrue(self.controller.dispatch_api("import_wms_session", [COOKIE])["ok"])
        self.controller._wms_check = Mock()
        self.controller._wms_check.start.return_value = {"ok": True}
        self.assertTrue(self.controller.check_wms()["ok"])
        self.controller._wms_check.start.assert_called_once_with(self.transport)
        self.assertEqual(self.controller.status()["connection"]["mode"], "direct")

    def test_no_saved_account_fallback_and_logout(self):
        self.controller._login_config = None
        self.assertEqual(self.controller.connect_wms()["code"], "login_required")
        self.transport.connect.assert_not_called()
        self.controller._transport = self.transport
        self.assertTrue(self.controller.logout_wms()["ok"])
        self.assertIsNone(self.controller._transport)
        self.assertIsNone(self.controller._login_config)
        self.transport.close.assert_called_once()

    def test_nonce_is_consumed_once(self):
        self.assertEqual(self.controller._consume_login(), {"nonce": "test-nonce"})
        with self.assertRaises(ValueError):
            self.controller._consume_login()

    def test_shutdown_closes_tray_windows_and_transport_once(self):
        self.controller.create_ui()
        self.controller.open_workbench()
        windows = (self.controller.bot_window,)
        self.assertIsNone(self.controller.main_window)
        self.assertTrue(self.controller.open_qc()["ok"])
        self.assertIsNone(self.controller.qc_window)
        self.assertEqual(self.controller.bot_window.title, self.access.window_title)
        self.controller._transport = self.transport
        self.controller.stop()
        self.controller.stop()
        self.runtime.stop.assert_called_once()
        self.transport.close.assert_called_once()
        self.assertTrue(all(window.stopped for window in windows))

    def test_setup_opens_configuration_without_installing_extension(self):
        with patch.object(self.controller, "login_wms", return_value={"ok": True}) as start:
            self.assertTrue(self.controller.dispatch_api("setup_api", [])["ok"])
        start.assert_called_once_with()
        self.launcher.open_extensions.assert_not_called()

    def test_close_button_quits_application_not_hides(self):
        with patch.object(self.controller, "quit_bot", return_value={"ok": True}) as quit_app:
            self.assertTrue(self.controller.close_workbench()["ok"])
            quit_app.assert_called_once_with()
        self.assertFalse(hasattr(self.controller, "tray"))
        self.assertFalse(self.controller.dispatch_api("set_chat_state", [False])["ok"])

    def test_native_close_stops_runtime(self):
        window = self.controller.create_ui()
        window.on_closed()
        self.assertTrue(self.controller.closed)
        self.runtime.stop.assert_called_once()
