"""Offline regression tests for idle health and independent warehouse recovery."""

import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from dem_bot import wms_sessions
from dem_bot.direct_wms import BASE, DirectWms
from dem_bot.wms_identity import LOGIN_INFO_PATH


def browser_config(site, *, account="123", token="fresh"):
    return {
        "browser_cookies": [
            dict(name=name, value=value, domain="ssc.shopee.vn", path="/", secure=True)
            for name, value in (
                ("wms_user_id", account),
                ("wms_user_skey", token),
                ("wms_setting_whs_v2", site),
            )
        ],
        "user_agent": "Chrome/test",
    }


def accepted(transport, *args, **kwargs):
    return {
        "retcode": 0,
        "data": {
            "user_id": transport.account,
            "whs_all": True,
            "list": [{"whs_id": transport.site}],
        },
    }


class WmsHealthTests(unittest.TestCase):
    def connection(self):
        connection = DirectWms(
            "test-health",
            lambda: {
                "warehouse_sessions": {
                    site: browser_config(site, token="old-" + site) for site in ("VNDL", "VNDB")
                }
            },
        )
        self.addCleanup(connection.close)
        with patch.object(DirectWms, "_json", autospec=True, side_effect=accepted):
            connection.connect()
        return connection

    def test_periodic_health_reads_identity_only_and_keeps_full_capability_proof(self):
        parent = self.connection()
        child = parent._site_transports["VNDL"]
        proof = dict(child.session_verification)
        with patch.object(child, "_json", return_value=accepted(child)) as read:
            health = child.revalidate_session()
        self.assertEqual(health.status, "healthy")
        read.assert_called_once_with("GET", BASE + LOGIN_INFO_PATH)
        self.assertEqual(child.session_verification, proof)
        self.assertTrue(proof["warehouse_context_verified"])

    def test_network_forbidden_and_invalid_identity_never_mean_logout(self):
        parent = self.connection()
        child = parent._site_transports["VNDL"]
        old = parent.snapshot()
        errors = [
            TimeoutError("private network details"),
            ConnectionError("private network details"),
            HTTPError(BASE, 403, "forbidden", {}, None),
            ValueError("API WMS không trả JSON hợp lệ."),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                with patch.object(child, "_json", side_effect=error):
                    health = child.revalidate_session(cooldown=0)
                self.assertEqual(health.status, "unavailable")
                self.assertNotIn("private", repr(health))
                self.assertTrue(child.ready)
                self.assertTrue(wms_sessions.desktop_matches(parent.owner, child.site, child))
                self.assertEqual(parent.snapshot(), old)

    def test_server_account_or_grant_mismatch_is_unavailable_not_auth_expiry(self):
        parent = self.connection()
        child = parent._site_transports["VNDL"]
        for info in (
            {"user_id": "456", "whs_all": True},
            {"user_id": "123", "whs_id_country": [{"whs_id": "VNDB"}]},
            {"user_id": "123"},
        ):
            with self.subTest(info=info):
                with patch.object(child, "_json", return_value={"retcode": 0, "data": info}):
                    self.assertEqual(child.revalidate_session(cooldown=0).status, "unavailable")

    def test_health_rejects_warehouse_cookie_changed_during_identity_read(self):
        parent = self.connection()
        child = parent._site_transports["VNDL"]

        def changed(*args):
            child.session.cookies.set("wms_setting_whs_v2", "VNDB", domain="ssc.shopee.vn")
            return accepted(child)

        with patch.object(child, "_json", side_effect=changed):
            self.assertEqual(child.revalidate_session().status, "unavailable")

    def test_only_explicit_auth_rejection_requires_login(self):
        parent = self.connection()
        child = parent._site_transports["VNDL"]
        for error in (
            HTTPError(BASE, 401, "unauthorized", {}, None),
            wms_sessions.WmsSessionError("expired", retcode=-224011),
        ):
            with self.subTest(error=type(error).__name__):
                with patch.object(child, "_json", side_effect=error):
                    health = child.revalidate_session(cooldown=0)
                self.assertEqual(health.status, "auth_required")
        with patch.object(child, "_json", return_value={"retcode": -224011, "data": {}}):
            self.assertEqual(child.revalidate_session(cooldown=0).status, "auth_required")
        with patch.object(child, "_json", return_value={"retcode": -123, "data": {}}):
            self.assertEqual(child.revalidate_session(cooldown=0).status, "unavailable")

    def test_cooldown_preserves_unavailable_instead_of_promoting_it_to_expiry(self):
        parent = self.connection()
        child = parent._site_transports["VNDL"]
        with patch.object(child, "_json", side_effect=TimeoutError()) as read:
            first = child.revalidate_session()
            second = child.revalidate_session()
        self.assertEqual((first.status, second.status), ("unavailable", "deferred"))
        self.assertEqual(second.reason, "cooldown")
        self.assertGreater(second.retry_after, 0)
        self.assertEqual(read.call_count, 1)
        self.assertTrue(child.ready)

    def test_health_skips_an_active_business_scope_without_reads(self):
        parent = self.connection()
        with parent.scope("VNDL"), patch.object(DirectWms, "_json") as read:
            self.assertEqual(parent.revalidate_session().status, "deferred")
            self.assertEqual(
                parent._site_transports["VNDL"].revalidate_session().status, "deferred"
            )
        read.assert_not_called()

    def test_busy_child_lock_defers_without_waiting(self):
        parent = self.connection()
        child = parent._site_transports["VNDL"]
        entered = threading.Event()
        release = threading.Event()

        def hold():
            with child.lock:
                entered.set()
                release.wait(3)

        thread = threading.Thread(target=hold)
        thread.start()
        self.assertTrue(entered.wait(2))
        try:
            self.assertEqual(child.revalidate_session().status, "deferred")
        finally:
            release.set()
            thread.join(3)

    def test_refresh_bool_compatibility_uses_same_child_cooldown(self):
        parent = self.connection()
        child = parent._site_transports["VNDL"]
        parent.payload_loader = Mock(side_effect=AssertionError("must not reuse login input"))
        with patch.object(child, "_json", return_value=accepted(child)) as read:
            self.assertTrue(parent.refresh_session())
            self.assertFalse(parent.refresh_session())
        self.assertEqual(read.call_count, 1)
        parent.payload_loader.assert_not_called()

    def test_recovered_warehouse_replaces_only_its_jar_and_registration(self):
        parent = self.connection()
        old_left, right = (parent._site_transports[site] for site in ("VNDL", "VNDB"))
        right.session.cookies.set("wms_device_id", "RIB-B", domain="ssc.shopee.vn")
        old_left.session.cookies.set("wms_device_id", "RIB-OLD", domain="ssc.shopee.vn")
        right_jar = parent.snapshot()["jars"]["VNDB"]
        with patch.object(DirectWms, "_json", autospec=True, side_effect=accepted):
            self.assertTrue(
                parent.install_warehouse_session(
                    "VNDL", browser_config("VNDL"), expected_account="123"
                )
            )
        left = parent._site_transports["VNDL"]
        self.assertIsNot(left, old_left)
        self.assertFalse(old_left.ready)
        self.assertIs(parent._site_transports["VNDB"], right)
        self.assertIs(left.session, parent._site_sessions["VNDL"])
        self.assertIs(left.session, parent.session)
        self.assertEqual(parent.snapshot()["jars"]["VNDB"], right_jar)
        self.assertEqual(left.session.cookies.get("wms_user_skey"), "fresh")
        self.assertIsNone(left.session.cookies.get("wms_device_id"))
        self.assertIs(left.recovery_needed, parent.recovery_needed)
        self.assertTrue(wms_sessions.desktop_matches(parent.owner, "VNDL", left))
        self.assertTrue(wms_sessions.desktop_matches(parent.owner, "VNDB", right))

    def test_failed_recovery_does_not_replace_any_warehouse(self):
        parent = self.connection()
        left = parent._site_transports["VNDL"]
        before = parent.snapshot()
        with patch.object(DirectWms, "_json", return_value={"retcode": -224011, "data": {}}):
            with self.assertRaises(wms_sessions.WmsSessionError):
                parent.install_warehouse_session(
                    "VNDL", browser_config("VNDL"), expected_account="123"
                )
        self.assertIs(parent._site_transports["VNDL"], left)
        self.assertEqual(parent.snapshot(), before)
        self.assertTrue(wms_sessions.desktop_matches(parent.owner, "VNDL", left))

    def test_cancel_after_probe_cannot_publish_or_close_existing_session(self):
        parent = self.connection()
        left = parent._site_transports["VNDL"]
        with patch.object(DirectWms, "_json", autospec=True, side_effect=accepted):
            with patch.object(wms_sessions, "connect_desktop") as register:
                self.assertFalse(
                    parent.install_warehouse_session(
                        "VNDL",
                        browser_config("VNDL"),
                        expected_account="123",
                        cancelled=lambda: True,
                        commit_lock=threading.RLock(),
                    )
                )
            register.assert_not_called()
        self.assertIs(parent._site_transports["VNDL"], left)
        self.assertTrue(left.ready)

    def test_cancel_while_waiting_commit_lock_cannot_publish_candidate(self):
        parent = self.connection()
        left = parent._site_transports["VNDL"]
        cancelled = threading.Event()

        class CommitGuard:
            def __enter__(self):
                cancelled.set()

            def __exit__(self, *_args):
                pass

        with patch.object(DirectWms, "_json", autospec=True, side_effect=accepted):
            self.assertFalse(
                parent.install_warehouse_session(
                    "VNDL",
                    browser_config("VNDL"),
                    expected_account="123",
                    cancelled=cancelled.is_set,
                    commit_lock=CommitGuard(),
                )
            )
        self.assertIs(parent._site_transports["VNDL"], left)
        self.assertTrue(wms_sessions.desktop_matches(parent.owner, "VNDL", left))

    def test_recovery_rejects_other_account_or_wrong_site_before_network(self):
        parent = self.connection()
        with patch.object(DirectWms, "_json") as read:
            for site, config, expected in (
                ("VNDL", browser_config("VNDL", account="456"), "123"),
                ("VNDL", browser_config("VNDB"), "123"),
                ("VNDL", browser_config("VNDL"), "456"),
            ):
                with self.subTest(site=site, expected=expected):
                    with self.assertRaises(ValueError):
                        parent.install_warehouse_session(site, config, expected_account=expected)
        read.assert_not_called()

    def test_recovery_defers_until_all_business_scopes_end(self):
        parent = self.connection()
        with parent.scope("VNDB"), patch.object(DirectWms, "_json") as read:
            self.assertFalse(
                parent.install_warehouse_session(
                    "VNDL", browser_config("VNDL"), expected_account="123"
                )
            )
        read.assert_not_called()

    def test_expired_child_is_not_silently_reregistered_by_scope(self):
        parent = self.connection()
        child = parent._site_transports["VNDL"]
        child._ready = False
        wms_sessions.detach_desktop(child)
        with patch.object(wms_sessions, "connect_desktop") as register:
            with self.assertRaises(ValueError), parent.scope("VNDL"):
                self.fail("expired child entered business scope")
        register.assert_not_called()
        with parent.scope("VNDB"):
            self.assertTrue(parent._site_transports["VNDB"].ready)

    def test_http_auth_rejection_signals_recovery_without_replaying_post(self):
        parent = self.connection()
        child = parent._site_transports["VNDL"]
        with patch.object(
            child, "_request_once", side_effect=HTTPError(BASE, 401, "expired", {}, None)
        ) as request:
            with self.assertRaises(HTTPError):
                child._request("POST", BASE + "/business", body={"qty": 1})
        self.assertEqual(request.call_count, 1)
        self.assertTrue(parent.recovery_needed.is_set())

    def test_retcode_auth_rejection_signals_recovery_without_replay(self):
        parent = self.connection()
        child = parent._site_transports["VNDL"]
        with patch.object(child, "_request", return_value=b'{"retcode": -224011}') as request:
            self.assertEqual(child._json("POST", BASE + "/business", {})["retcode"], -224011)
        self.assertEqual(request.call_count, 1)
        self.assertTrue(parent.recovery_needed.is_set())

    def test_browser_probe_exhausted_deadline_never_opens_network(self):
        with (
            patch("dem_bot.direct_wms.time.monotonic", return_value=20),
            patch("requests.Session.request") as request,
        ):
            with self.assertRaises(TimeoutError):
                DirectWms.probe_browser_session("VNDL", browser_config("VNDL"), deadline=19)
        request.assert_not_called()
