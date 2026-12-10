"""Credential isolation, one submission, and waiting for remote check recovery."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from dem_bot import wms_autologin as auth, wms_login, wms_sessions
from tests import test_session_recovery as recovery
from tests import test_wms_login as login_fixtures


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.storage = {}
        self.vault = Mock()
        self.vault.set_password.side_effect = lambda service, key, value: self.storage.__setitem__(
            (service, key), value
        )
        self.vault.get_password.side_effect = lambda service, key: self.storage.get((service, key))
        self.vault.delete_password.side_effect = lambda service, key: self.storage.pop(
            (service, key)
        )
        p = patch.object(auth, "_vault", return_value=self.vault)
        p.start()
        self.addCleanup(p.stop)

    def test_saved_password_never_written_to_data_directory_and_account_scoped(self):
        auth.save(self.root, "123", "test.user", "private-password")
        saved = auth.load(self.root, "123")
        self.assertEqual(saved.password, "private-password")
        self.assertNotIn("private-password", repr(saved))
        self.assertIsNone(auth.load(self.root, "456"))
        self.assertIsNone(auth.load(self.root / "other", "123"))
        self.assertEqual(list(self.root.iterdir()), [])
        auth.remove(self.root)
        self.assertIsNone(auth.load(self.root))

    def test_secret_store_failure_has_fixed_message(self):
        self.vault.set_password.side_effect = RuntimeError("SECRET")
        with self.assertRaises(auth.AutoLoginError) as failure:
            auth.save(self.root, "123", "test.user", "password")
        self.assertNotIn("SECRET", str(failure.exception))

    def test_invalid_inputs_never_reach_vault(self):
        for account, user, password in [("", "x", "p"), ("123", "x\n", "p"), ("123", "x", "")]:
            with self.assertRaises(auth.AutoLoginError):
                auth.save(self.root, account, user, password)
        self.vault.set_password.assert_not_called()


class BrowserAutoLoginTests(unittest.TestCase):
    def browser(self, url):
        browser = wms_login.LoginBrowser(".", threading.Event())
        self.addCleanup(browser.http.close)
        browser.credentials = auth.Credentials("123", "test.user", "dummy-password")
        browser.call = Mock(
            side_effect=lambda method, *args: (
                {"targetInfos": [{"type": "page", "url": url, "targetId": "page"}]}
                if method == "Target.getTargets"
                else {"sessionId": "session"}
            )
        )
        browser.evaluate = Mock(return_value=True)
        return browser

    def test_submits_once_even_when_page_stays_on_login(self):
        browser = self.browser(auth.LOGIN_ORIGIN + "/authenticate/login")
        browser.auto_sign_in()
        browser.auto_sign_in()
        browser.evaluate.assert_called_once()
        self.assertIn(auth.LOGIN_ORIGIN, browser.evaluate.call_args.args[1])

    def test_external_or_similar_domain_never_receives_credentials(self):
        for url in [
            "https://evil.example/login",
            auth.LOGIN_ORIGIN + ".evil.example/authenticate/login",
            "http://wms.business.accounts.shopee.com/authenticate/login",
            "https://evil@wms.business.accounts.shopee.com/authenticate/login",
        ]:
            browser = self.browser(url)
            browser.auto_sign_in()
            browser.evaluate.assert_not_called()

    def test_absent_form_can_be_checked_again_but_ambiguous_submit_cannot(self):
        browser = self.browser(auth.LOGIN_ORIGIN + "/authenticate/login")
        browser.evaluate.side_effect = [False, True]
        browser.auto_sign_in()
        browser.auto_sign_in()
        self.assertEqual(browser.evaluate.call_count, 2)
        browser.evaluate.reset_mock(side_effect=True)
        browser.auto_sign_in()
        browser.evaluate.assert_not_called()

    def test_navigation_after_submit_does_not_repeat_password(self):
        browser = self.browser(auth.LOGIN_ORIGIN + "/authenticate/login")
        browser.evaluate.side_effect = wms_login.PageLoading("navigated")
        browser.auto_sign_in()
        browser.auto_sign_in()
        browser.evaluate.assert_called_once()


class AutoLoginFlowTests(unittest.TestCase):
    run_login = login_fixtures.WmsLoginTests.run_login

    def setUp(self):
        login_fixtures.WmsLoginTests.setUp(self)

    def test_missing_session_autofills_then_verifies_both_warehouses(self):
        browser = login_fixtures.FakeBrowser(
            [None, login_fixtures.snapshot("VNDL"), login_fixtures.snapshot("VNDB")], self.events
        )
        browser.auto_sign_in = Mock()
        result = self.run_login(
            browser,
            silent=True,
            expected_account="123",
            credentials=auth.Credentials("123", "test.user", "dummy"),
        )
        browser.auto_sign_in.assert_called_once()
        self.assertEqual(set(result["warehouse_sessions"]), {"VNDL", "VNDB"})
        self.assertEqual(len([event for event in self.events if event[0] == "probe"]), 4)
        self.assertTrue(browser.closed)

    def test_mismatched_saved_account_never_starts_browser(self):
        browser = login_fixtures.FakeBrowser([None], self.events)
        with self.assertRaises(wms_login.LoginError):
            self.run_login(
                browser,
                silent=True,
                expected_account="123",
                credentials=auth.Credentials("456", "wrong.user", "dummy"),
            )
        self.assertFalse(browser.started)


class RemoteRecoveryTests(unittest.TestCase):
    def setUp(self):
        recovery.SessionRecoveryTests.setUp(self)
        self.credentials = auth.Credentials("123", "test.user", "dummy-password")
        p = patch.object(auth, "load", return_value=self.credentials)
        p.start()
        self.addCleanup(p.stop)

    def test_recovery_passes_credentials_and_waiting_command_continues(self):
        self.controller.connect_wms = Mock(return_value={"ok": False})
        self.controller._transport.ready = False

        def login(*args, **kwargs):
            self.assertIs(kwargs["credentials"], self.credentials)
            self.assertEqual(kwargs["expected_account"], "123")
            self.assertEqual(kwargs["timeout"], 90)
            self.controller._transport.ready = True
            return self.payload

        with (
            patch("dem_bot.wms_login.login", side_effect=login),
            patch("dem_bot.desktop.wms_sessions.register_warehouse_session"),
        ):
            self.controller.ensure_wms()
        self.assertEqual(self.controller._login_state, "connected")

    def test_status_never_returns_password_and_remove_cancels_recovery(self):
        state = self.controller.autologin_status()
        self.assertNotIn("dummy-password", json.dumps(state))
        with patch.object(auth, "remove") as remove:
            old = self.controller._login_generation
            self.controller.remove_autologin()
        self.assertGreater(self.controller._login_generation, old)
        remove.assert_called_once()

    def test_failed_login_sets_backoff_and_preserves_work(self):
        with patch("dem_bot.wms_login.login", side_effect=RuntimeError("SECRET")):
            self.controller._schedule_session_recovery(["VNDL"])
            recovery.SessionRecoveryTests.join_worker(self)
        self.assertIs(self.controller._transport, self.transport)
        self.assertNotIn("SECRET", self.controller._login_detail)
        self.assertFalse(self.controller._schedule_session_recovery(["VNDL"]))

    def test_check_refresh_waits_for_owner_initializer(self):
        token = wms_sessions.request_owner.set("autologin-test")
        self.addCleanup(wms_sessions.request_owner.reset, token)

        class Coordinator:
            def refresh_warehouse(self, site):
                return False

        coordinator = Coordinator()
        initializer = Mock()
        with (
            patch.dict(wms_sessions._WAREHOUSE_SESSIONS, {"autologin-test": coordinator}),
            patch.dict(wms_sessions._SESSION_INITIALIZERS, {"autologin-test": initializer}),
            patch.object(wms_sessions, "status", return_value={"VNDL": {"connected": True}}),
        ):
            self.assertTrue(wms_sessions.try_refresh("VNDL"))
        initializer.assert_called_once()
