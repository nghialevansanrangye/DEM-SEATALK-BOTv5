"""Silent recovery integrates with desktop lifecycle without WMS calls."""

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dem_bot.desktop import DesktopController
from dem_bot.local_ui import DesktopAccess


class SessionRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        runtime = SimpleNamespace(
            data_dir=Path(temporary.name),
            owner="recovery-test",
            max_bytes=10000,
            access=DesktopAccess(),
            status=Mock(return_value={}),
        )
        self.controller = DesktopController(runtime, launcher=Mock())
        self.controller._session_store = Mock()
        self.controller._session_store.load.return_value = {"account": "123"}
        self.transport = SimpleNamespace(
            lock=threading.RLock(),
            _active_scopes=0,
            account="123",
            ready=True,
            install_warehouse_session=Mock(return_value=True),
            checkpoint=Mock(),
        )
        self.controller._transport = self.transport
        self.payload = {"warehouse_sessions": {"VNDL": {"opaque": "test-session"}}}
        self.profile = patch("dem_bot.wms_profile.has_profile", return_value=True)
        self.profile.start()
        self.addCleanup(self.profile.stop)

    def join_worker(self):
        worker = self.controller._browser_login_thread
        if worker is not None:
            worker.join(3)
            self.assertFalse(worker.is_alive())

    def test_recovery_is_single_flight_and_replaces_only_requested_site(self):
        entered, release = threading.Event(), threading.Event()

        def login(_directory, **kwargs):
            self.assertTrue(kwargs["silent"])
            self.assertEqual(kwargs["expected_account"], "123")
            self.assertEqual(kwargs["requested_sites"], ("VNDL",))
            entered.set()
            self.assertTrue(release.wait(2))
            return self.payload

        with (
            patch("dem_bot.wms_login.login", side_effect=login) as broker,
            patch("dem_bot.desktop.wms_sessions.register_warehouse_session"),
        ):
            self.assertTrue(self.controller._schedule_session_recovery(["VNDL"]))
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.controller._schedule_session_recovery(["VNDL"]))
            self.assertTrue(self.controller.status()["login"]["hidden"])
            release.set()
            self.join_worker()
        broker.assert_called_once()
        self.transport.install_warehouse_session.assert_called_once()
        call = self.transport.install_warehouse_session.call_args
        self.assertEqual(call.args, ("VNDL", self.payload["warehouse_sessions"]["VNDL"]))
        self.assertEqual(call.kwargs["expected_account"], "123")
        self.transport.checkpoint.assert_called_once()
        self.assertIs(self.controller._transport, self.transport)

    def test_active_task_finishes_before_browser_recovery_starts(self):
        self.transport._active_scopes = 1
        entered = threading.Event()

        def login(*_args, **_kwargs):
            entered.set()
            return self.payload

        with (
            patch("dem_bot.wms_login.login", side_effect=login),
            patch("dem_bot.desktop.wms_sessions.register_warehouse_session"),
        ):
            self.controller._schedule_session_recovery(["VNDL"])
            self.assertFalse(entered.wait(0.1))
            self.transport._active_scopes = 0
            self.assertTrue(entered.wait(2))
            self.join_worker()

    def test_cancelled_recovery_cannot_replace_or_save_session(self):
        entered, release = threading.Event(), threading.Event()

        def login(*_args, **_kwargs):
            entered.set()
            self.assertTrue(release.wait(2))
            return self.payload

        with patch("dem_bot.wms_login.login", side_effect=login):
            self.controller._schedule_session_recovery(["VNDL"])
            self.assertTrue(entered.wait(2))
            self.controller._cancel_browser_login()
            release.set()
            self.join_worker()
        self.transport.install_warehouse_session.assert_not_called()
        self.transport.checkpoint.assert_not_called()

    def test_failure_preserves_transport_and_does_not_leak_remote_error(self):
        with patch("dem_bot.wms_login.login", side_effect=TimeoutError("SECRET")):
            self.controller._schedule_session_recovery(["VNDL"])
            self.join_worker()
        self.assertIs(self.controller._transport, self.transport)
        self.transport.install_warehouse_session.assert_not_called()
        self.assertNotIn("SECRET", self.controller._login_detail)
        self.assertIn("Các đơn được giữ nguyên", self.controller._login_detail)

    def test_logout_or_cooldown_or_absent_profile_never_starts_browser(self):
        with patch("dem_bot.wms_login.login") as broker:
            self.controller._auto_login_enabled = False
            self.assertFalse(self.controller._schedule_session_recovery())
            self.controller._auto_login_enabled = True
            self.controller._recovery_after = float("inf")
            self.assertFalse(self.controller._schedule_session_recovery())
            self.controller._recovery_after = 0
            with patch("dem_bot.wms_profile.has_profile", return_value=False):
                self.assertFalse(self.controller._schedule_session_recovery())
            broker.assert_not_called()

    def test_missing_saved_account_does_not_auto_pick_a_profile_account(self):
        self.controller._transport = None
        self.controller._session_store.load.return_value = {}
        self.assertFalse(self.controller._schedule_session_recovery())

    def test_revoked_profile_blocks_saved_api_session_after_restart(self):
        from dem_bot import wms_profile

        self.controller._transport = None
        self.controller._transport_factory = Mock()
        wms_profile.clear_profile(self.controller.runtime.data_dir)
        result = self.controller.connect_wms()
        self.assertEqual(result["code"], "login_required")
        self.controller._transport_factory.assert_not_called()

    def test_explicit_reconnect_after_logout_can_restore_api_without_reusing_browser(self):
        from dem_bot import wms_profile

        self.profile.stop()
        self.controller._transport = None
        wms_profile.clear_profile(self.controller.runtime.data_dir)
        saved = {
            "account": "123",
            "profile_revocation": wms_profile.revocation_id(self.controller.runtime.data_dir),
        }
        self.controller._session_store.load.return_value = saved
        candidate = Mock()
        candidate.restore.return_value = {"site": "VNDL"}
        self.controller._transport_factory = Mock(return_value=candidate)
        with patch("dem_bot.desktop.wms_sessions.register_warehouse_session"):
            self.assertTrue(self.controller.connect_wms()["ok"])
        candidate.restore.assert_called_once_with(saved)
        self.assertFalse(wms_profile.has_profile(self.controller.runtime.data_dir))
