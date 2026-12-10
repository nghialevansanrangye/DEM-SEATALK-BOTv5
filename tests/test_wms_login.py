"""Offline sign-in lifecycle tests; no browser process or WMS request is made."""

import unittest
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from dem_bot import wms_login


def browser_config(site, *, account="123", token=None):
    values = [
        ("wms_user_id", account),
        ("wms_user_skey", token or "test-" + site),
        ("wms_setting_whs_v2", site),
        ("setting_whs_v2", site),
        ("setting_whs", site),
        ("wms_device_id", "RIB-" + site),
    ]
    return {
        "browser_cookies": [
            dict(name=name, value=value, domain="wms.ssc.shopee.vn", path="/", secure=True)
            for name, value in values
        ],
        "user_agent": "Chrome/test",
    }


def snapshot(site, *, account="123", sites=None):
    return {
        "site": site,
        "account": account,
        "sites": set(wms_login.SITES) if sites is None else sites,
        "config": browser_config(site, account=account) if site else None,
        "session": "test-tab",
    }


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def monotonic(self):
        return self.now


class FakeStop:
    def __init__(self, clock):
        self.clock = clock
        self.stopped = False

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, seconds):
        self.clock.now += seconds
        return self.stopped


class FakeBrowser:
    def __init__(self, snapshots, events):
        self.snapshots = list(snapshots)
        self.events = events
        self.started = False
        self.closed = False
        self.selections = []
        self.select_result = True

    def start(self):
        self.started = True

    def snapshot(self):
        value = self.snapshots.pop(0) if len(self.snapshots) > 1 else self.snapshots[0]
        if isinstance(value, Exception):
            raise value
        return value

    def select(self, current, site):
        self.selections.append(site)
        self.events.append(("select", site))
        return self.select_result

    def close(self):
        self.closed = True


class WmsLoginTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.stop = FakeStop(self.clock)
        self.events = []
        self.progress = []
        self.clock_patch = patch.object(wms_login.time, "monotonic", self.clock.monotonic)
        self.clock_patch.start()
        self.addCleanup(self.clock_patch.stop)

    def run_login(self, browser, probe=None, timeout=5, **kwargs):
        def successful_probe(site, config):
            self.events.append(("probe", site))
            return {"site": site, "account": "123"}

        return wms_login.login(
            "unused-test-directory",
            stop_event=self.stop,
            progress=self.progress.append,
            timeout=timeout,
            browser_factory=lambda directory, stop: browser,
            probe=successful_probe if probe is None else probe,
            **kwargs,
        )

    def test_both_warehouses_are_rechecked_after_real_selection(self):
        first, second = snapshot("VNDL"), snapshot("VNDB")
        browser = FakeBrowser([first, second], self.events)
        result = self.run_login(browser)
        self.assertTrue(browser.started)
        self.assertTrue(browser.closed)
        self.assertEqual(
            self.events,
            [
                ("probe", "VNDL"),
                ("select", "VNDB"),
                ("probe", "VNDB"),
                ("probe", "VNDL"),
                ("probe", "VNDB"),
            ],
        )
        self.assertEqual(
            result, {"warehouse_sessions": {"VNDL": first["config"], "VNDB": second["config"]}}
        )
        self.assertNotEqual(
            first["config"]["browser_cookies"][1]["value"],
            second["config"]["browser_cookies"][1]["value"],
        )
        self.assertTrue(any("kiểm tra lại" in message for message in self.progress))

    def test_first_warehouse_invalidated_by_second_is_never_accepted(self):
        browser = FakeBrowser([snapshot("VNDL"), snapshot("VNDB")], self.events)
        counts = {"VNDL": 0, "VNDB": 0}

        def probe(site, config):
            counts[site] += 1
            if site == "VNDL" and counts[site] == 2:
                raise ValueError("server rejected old session")
            return {"site": site, "account": "123"}

        with self.assertRaisesRegex(wms_login.LoginError, "VNDL"):
            self.run_login(browser, probe)
        self.assertTrue(browser.closed)
        self.assertEqual(counts["VNDL"], 2)

    def test_rotated_configs_from_initial_and_final_probes_are_retained(self):
        browser = FakeBrowser([snapshot("VNDL"), snapshot("VNDB")], self.events)
        counts = {"VNDL": 0, "VNDB": 0}

        def probe(site, config):
            counts[site] += 1
            expected = "test-" + site if counts[site] == 1 else "rotation-1-" + site
            self.assertEqual(config["browser_cookies"][1]["value"], expected)
            updated = browser_config(site, token="rotation-" + str(counts[site]) + "-" + site)
            return {"site": site, "account": "123", "config": updated}

        result = self.run_login(browser, probe)
        for site, config in result["warehouse_sessions"].items():
            self.assertEqual(config["browser_cookies"][1]["value"], "rotation-2-" + site)

    def test_cancellation_before_start_never_accepts_or_probes(self):
        browser = FakeBrowser([snapshot("VNDL")], self.events)
        self.stop.set()
        with self.assertRaisesRegex(wms_login.LoginError, "hủy"):
            self.run_login(browser)
        self.assertEqual(self.events, [])

    def test_cancellation_during_first_probe_never_accepts(self):
        browser = FakeBrowser([snapshot("VNDL"), snapshot("VNDB")], self.events)

        def probe(site, config):
            self.stop.set()
            return {"site": site, "account": "123"}

        with self.assertRaisesRegex(wms_login.LoginError, "hủy"):
            self.run_login(browser, probe)
        self.assertTrue(browser.closed)

    def test_cancellation_during_last_recheck_never_accepts(self):
        browser = FakeBrowser([snapshot("VNDL"), snapshot("VNDB")], self.events)
        calls = []

        def probe(site, config):
            calls.append(site)
            if len(calls) == 4:
                self.stop.set()
            return {"site": site, "account": "123"}

        with self.assertRaisesRegex(wms_login.LoginError, "hủy"):
            self.run_login(browser, probe)
        self.assertTrue(browser.closed)
        self.assertEqual(calls, ["VNDL", "VNDB", "VNDL", "VNDB"])

    def test_account_changed_in_browser_does_not_mix_sessions(self):
        browser = FakeBrowser([snapshot("VNDL"), snapshot("VNDB", account="456")], self.events)
        with self.assertRaisesRegex(wms_login.LoginError, "Tài khoản WMS đã đổi"):
            self.run_login(browser)
        self.assertTrue(browser.closed)
        self.assertEqual(self.events, [("probe", "VNDL"), ("select", "VNDB")])

    def test_final_probe_account_mismatch_rejects_bundle(self):
        browser = FakeBrowser([snapshot("VNDL"), snapshot("VNDB")], self.events)
        calls = []

        def probe(site, config):
            calls.append(site)
            return {"site": site, "account": "456" if len(calls) == 3 else "123"}

        with self.assertRaises(wms_login.LoginError):
            self.run_login(browser, probe)
        self.assertTrue(browser.closed)

    def test_final_probe_wrong_site_rejects_bundle(self):
        browser = FakeBrowser([snapshot("VNDL"), snapshot("VNDB")], self.events)
        calls = []

        def probe(site, config):
            calls.append(site)
            return {"site": "VNDB" if len(calls) == 3 else site, "account": "123"}

        with self.assertRaises(wms_login.LoginError):
            self.run_login(browser, probe)
        self.assertTrue(browser.closed)

    def test_one_authorized_warehouse_is_kept_without_inventing_other(self):
        browser = FakeBrowser([snapshot("VNDB", sites={"VNDB"})], self.events)
        result = self.run_login(browser)
        self.assertEqual(set(result["warehouse_sessions"]), {"VNDB"})
        self.assertEqual(self.events, [("probe", "VNDB"), ("probe", "VNDB")])
        self.assertEqual(browser.selections, [])
        self.assertTrue(browser.closed)

    def test_no_supported_permissions_is_an_explicit_failure(self):
        browser = FakeBrowser([snapshot("VNDL", sites=set())], self.events)
        with self.assertRaisesRegex(wms_login.LoginError, "chưa có quyền"):
            self.run_login(browser)
        self.assertEqual(self.events, [])
        self.assertTrue(browser.closed)

    def test_authenticated_unsupported_selected_warehouse_uses_wms_menu(self):
        browser = FakeBrowser([snapshot(None), snapshot("VNDL"), snapshot("VNDB")], self.events)
        result = self.run_login(browser)
        self.assertEqual(set(result["warehouse_sessions"]), {"VNDL", "VNDB"})
        self.assertEqual(self.events[0], ("select", "VNDL"))
        self.assertTrue(browser.closed)

    def test_unavailable_warehouse_menu_times_out_without_fabricated_session(self):
        browser = FakeBrowser([snapshot(None)], self.events)
        browser.select_result = False
        with self.assertRaises(wms_login.LoginError):
            self.run_login(browser, timeout=3)
        self.assertTrue(browser.closed)
        self.assertTrue(browser.selections)
        self.assertFalse(any(kind == "probe" for kind, site in self.events))

    def test_login_browser_fatal_error_is_not_swallowed_until_timeout(self):
        browser = FakeBrowser([wms_login.LoginError("Cửa sổ đã đóng")], self.events)
        with self.assertRaisesRegex(wms_login.LoginError, "Cửa sổ đã đóng"):
            self.run_login(browser)
        self.assertEqual(self.clock.now, 100.0)
        self.assertTrue(browser.closed)

    def test_transient_page_navigation_is_retried(self):
        browser = FakeBrowser(
            [wms_login.PageLoading("navigation"), snapshot("VNDL"), snapshot("VNDB")], self.events
        )
        result = self.run_login(browser)
        self.assertEqual(set(result["warehouse_sessions"]), {"VNDL", "VNDB"})
        self.assertEqual(self.clock.now, 102.0)
        self.assertTrue(browser.closed)

    def test_silent_recovery_never_accepts_another_account(self):
        browser = FakeBrowser([snapshot("VNDL", account="456")], self.events)
        with self.assertRaisesRegex(wms_login.LoginError, "tài khoản khác"):
            self.run_login(browser, silent=True, expected_account="123", requested_sites=("VNDL",))
        self.assertEqual(self.events, [])
        self.assertTrue(browser.silent)
        self.assertTrue(browser.closed)

    def test_silent_recovery_targets_only_failed_warehouse(self):
        browser = FakeBrowser([snapshot("VNDB"), snapshot("VNDL")], self.events)
        result = self.run_login(
            browser, silent=True, expected_account="123", requested_sites=("VNDL",)
        )
        self.assertEqual(set(result["warehouse_sessions"]), {"VNDL"})
        self.assertEqual(self.events, [("select", "VNDL"), ("probe", "VNDL"), ("probe", "VNDL")])
        self.assertFalse(any("bằng tài khoản" in text for text in self.progress))

    def test_requested_warehouse_without_permission_is_not_replaced_by_other(self):
        browser = FakeBrowser([snapshot("VNDB", sites={"VNDB"})], self.events)
        with self.assertRaisesRegex(wms_login.LoginError, "chưa có quyền kho"):
            self.run_login(browser, silent=True, expected_account="123", requested_sites=("VNDL",))
        self.assertEqual(self.events, [])

    def test_timed_out_final_probe_never_returns_a_session(self):
        browser = FakeBrowser([snapshot("VNDL", sites={"VNDL"})], self.events)
        calls = []

        def probe(site, config):
            calls.append(site)
            if len(calls) == 2:
                self.clock.now += 6
            return {"site": site, "account": "123"}

        with self.assertRaisesRegex(wms_login.LoginError, "thời gian chờ"):
            self.run_login(browser, probe)
        self.assertTrue(browser.closed)

    def test_silent_recovery_requires_known_account_before_launch(self):
        browser = FakeBrowser([snapshot("VNDL")], self.events)
        with self.assertRaisesRegex(wms_login.LoginError, "Chưa xác định tài khoản"):
            self.run_login(browser, silent=True)
        self.assertFalse(browser.started)


class WmsLoginValidationTests(unittest.TestCase):
    def test_capture_drops_other_domains_and_expired_cookies(self):
        cookies = browser_config("VNDL")["browser_cookies"] + [
            {"name": "external", "value": "never-import", "domain": "accounts.google.com"},
            {"name": "parent", "value": "never-import", "domain": ".shopee.vn"},
            {"name": "old", "value": "expired", "domain": "wms.ssc.shopee.vn", "expires": 99},
        ]
        site, account, config = wms_login.captured_config(cookies, "Chrome/test", now=100)
        self.assertEqual((site, account), ("VNDL", "123"))
        self.assertEqual(len(config["browser_cookies"]), 6)
        self.assertFalse(
            {"external", "parent", "old"} & {record["name"] for record in config["browser_cookies"]}
        )

    def test_expired_wms_authentication_cookie_is_not_accepted(self):
        cookies = browser_config("VNDL")["browser_cookies"]
        cookies[1]["expires"] = 100
        with self.assertRaises(wms_login.LoginError):
            wms_login.captured_config(cookies, "Chrome/test", now=100)

    def test_capture_validates_cookie_shape_and_does_not_leak_values(self):
        for value in (
            None,
            [None],
            [
                {
                    "name": "bad",
                    "value": "private-token",
                    "domain": "wms.ssc.shopee.vn",
                    "expires": "bad",
                }
            ],
        ):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(wms_login.LoginError) as caught:
                    wms_login.captured_config(value, "Chrome/test", now=100)
                self.assertNotIn("private-token", str(caught.exception))

    def test_page_must_be_completed_https_login_on_exact_wms_host(self):
        self.assertTrue(wms_login.wms_page("https://wms.ssc.shopee.vn/home"))
        self.assertTrue(wms_login.wms_page("https://wms.ssc.shopee.vn:443/v2/returninbound/qc"))
        for url in (
            "http://wms.ssc.shopee.vn/home",
            "https://wms.ssc.shopee.vn.evil.test/home",
            "https://wms.ssc.shopee.vn@evil.test/home",
            "https://evil.test/home",
            "https://user:pass@wms.ssc.shopee.vn/home",
            "https://wms.ssc.shopee.vn:9443/home",
            "https://wms.ssc.shopee.vn/login",
            "https://wms.ssc.shopee.vn/v2/tob/callback?code=test",
            "https://wms.ssc.shopee.vn:bad/home",
            None,
        ):
            with self.subTest(url=url):
                self.assertFalse(wms_login.wms_page(url))

    def test_permissions_use_server_account_and_only_supported_warehouses(self):
        info = {
            "user_id": 123,
            "whs_id_country": [{"whs_id": "VNDL"}, {"whs_id": "VNDB"}, {"whs_id": "OTHER"}, None],
        }
        self.assertEqual(wms_login.allowed_sites(info, "123"), {"VNDL", "VNDB"})
        self.assertEqual(
            wms_login.allowed_sites({"user_id": 123, "whs_all": True}, "123"), {"VNDL", "VNDB"}
        )
        self.assertEqual(
            wms_login.allowed_sites({"user_id": 123, "whs_id_country": []}, "123"), set()
        )
        for invalid in (None, {"user_id": 456, "whs_all": True}, {"user_id": 123}):
            with self.assertRaises(wms_login.LoginError):
                wms_login.allowed_sites(invalid, "123")

    def test_missing_vue_menu_returns_failure_without_cookie_mutation(self):
        browser = wms_login.LoginBrowser(".", Mock())
        try:
            with patch.object(browser, "evaluate", return_value=False) as evaluate:
                self.assertFalse(browser.select({"session": "test-tab"}, "VNDB"))
                self.assertEqual(evaluate.call_args.args[0], "test-tab")
            with patch.object(browser, "evaluate") as evaluate:
                with self.assertRaises(wms_login.LoginError):
                    browser.select({"session": "test-tab"}, "UNSUPPORTED")
                evaluate.assert_not_called()
        finally:
            browser.http.close()

    def test_snapshot_keeps_authenticated_page_with_unsupported_selected_warehouse(self):
        browser = wms_login.LoginBrowser(".", Mock())
        browser.user_agent = "Chrome/test"
        info = {"user_id": 123, "whs_id_country": [{"whs_id": site} for site in wms_login.SITES]}
        cookies = browser_config("OTHER")["browser_cookies"]
        try:
            with (
                patch.object(
                    browser,
                    "call",
                    side_effect=[
                        {
                            "targetInfos": [
                                {
                                    "type": "page",
                                    "url": "https://wms.ssc.shopee.vn/home",
                                    "targetId": "target",
                                }
                            ]
                        },
                        {"sessionId": "attached"},
                        {"cookies": cookies},
                    ],
                ),
                patch.object(browser, "evaluate", return_value=info),
            ):
                state = browser.snapshot()
            self.assertEqual(state["account"], "123")
            self.assertEqual(state["sites"], {"VNDL", "VNDB"})
            self.assertEqual(state["session"], "attached")
            self.assertIsNone(state["site"])
            self.assertIsNone(state["config"])
        finally:
            browser.http.close()

    def test_snapshot_never_reads_cookies_or_executes_script_on_foreign_page(self):
        browser = wms_login.LoginBrowser(".", Mock())
        try:
            with (
                patch.object(
                    browser,
                    "call",
                    return_value={
                        "targetInfos": [
                            {
                                "type": "page",
                                "url": "https://wms.ssc.shopee.vn.evil.test/home",
                                "targetId": "untrusted",
                            }
                        ]
                    },
                ) as call,
                patch.object(browser, "evaluate") as evaluate,
            ):
                self.assertIsNone(browser.snapshot())
            call.assert_called_once_with("Target.getTargets")
            evaluate.assert_not_called()
        finally:
            browser.http.close()

    def test_close_survives_socket_failure_and_retains_owned_profile(self):
        browser = wms_login.LoginBrowser(".", Mock())
        browser.socket = Mock()
        browser.socket.close.side_effect = OSError("already closed")
        browser.process = Mock()
        browser.lease = Mock()
        lease = browser.lease
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(browser.http, "close") as close_http,
        ):
            browser.profile = Path(directory)
            (browser.profile / "Local State").write_text("test profile", encoding="utf-8")
            browser.close()
            self.assertTrue((browser.profile / "Local State").exists())
        close_http.assert_called_once()
        lease.close.assert_called_once()

    def test_close_does_not_delete_profile_when_process_shutdown_is_unconfirmed(self):
        browser = wms_login.LoginBrowser(".", Mock())
        browser.process = Mock()
        browser.process.wait.side_effect = subprocess.TimeoutExpired("owned-test-process", 5)
        browser.process.terminate.side_effect = OSError("shutdown failed")
        browser.lease = Mock()
        lease = browser.lease
        with patch.object(browser.http, "close") as close_http:
            browser.close()
        close_http.assert_called_once()
        lease.close.assert_called_once()

    def test_close_never_deletes_external_or_shared_profile(self):
        browser = wms_login.LoginBrowser(".", Mock())
        with tempfile.TemporaryDirectory() as directory:
            browser.profile = Path(directory)
            (browser.profile / "keep.txt").write_text("untouched", encoding="utf-8")
            browser.close()
            self.assertTrue((browser.profile / "keep.txt").exists())

    def test_silent_browser_does_not_launch_without_prior_profile(self):
        stop = Mock()
        stop.is_set.return_value = False
        with tempfile.TemporaryDirectory() as directory:
            browser = wms_login.LoginBrowser(directory, stop)
            browser.silent = True
            try:
                with patch.object(wms_login.subprocess, "Popen") as launch:
                    with self.assertRaisesRegex(wms_login.LoginError, "Chưa có hồ sơ"):
                        browser.start()
                    launch.assert_not_called()
            finally:
                browser.close()

    def test_silent_launch_has_no_visible_window_and_uses_new_endpoint(self):
        self.check_browser_launch(silent=True)

    def test_mismatched_debugger_endpoint_is_never_attached(self):
        self.check_browser_launch(silent=False, wrong_endpoint=True)

    def check_browser_launch(self, *, silent, wrong_endpoint=False):
        stop = Mock()
        stop.is_set.return_value = False
        with tempfile.TemporaryDirectory() as directory:
            browser = wms_login.LoginBrowser(directory, stop)
            browser.silent = silent
            profile = Path(directory) / "wms-browser-profile"
            profile.mkdir()
            (profile / "Local State").write_text("{}", encoding="utf-8")
            endpoint_file = profile / "DevToolsActivePort"
            endpoint_file.write_text("2000\n/devtools/browser/old", encoding="utf-8")
            process = Mock()
            process.poll.return_value = None

            def launch(arguments, **options):
                self.assertFalse(endpoint_file.exists())
                self.assertEqual("--headless=new" in arguments, silent)
                self.assertEqual("--new-window" in arguments, not silent)
                self.assertIn("--user-data-dir=" + str(profile.resolve()), arguments)
                endpoint_file.write_text("2001\n/devtools/browser/fresh", encoding="utf-8")
                return process

            response = Mock()
            response.json.return_value = {
                "webSocketDebuggerUrl": "ws://127.0.0.1:2001/devtools/browser/"
                + ("unexpected" if wrong_endpoint else "fresh"),
                "User-Agent": "Chrome/test",
            }
            try:
                with (
                    patch("dem_bot.wms_profile.active_browser", return_value=False),
                    patch.object(wms_login, "find_chrome", return_value=Path("test-chrome.exe")),
                    patch.object(wms_login.subprocess, "Popen", side_effect=launch),
                    patch.object(browser.http, "get", return_value=response),
                    patch.object(wms_login.websocket, "create_connection") as connect,
                ):
                    if wrong_endpoint:
                        with self.assertRaisesRegex(wms_login.LoginError, "Địa chỉ"):
                            browser.start()
                        connect.assert_not_called()
                    else:
                        browser.start()
                        connect.assert_called_once()
            finally:
                browser.close()
            self.assertTrue((profile / "Local State").exists())
