"""Native WMS sessions replace Chrome imports and never retain raw cookies."""

import io
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot import wms_sessions as sessions


def cookies(site="VNDL", account="123"):
    return [
        {"name": name, "value": value, "domain": ".shopee.vn", "path": "/"}
        for name, value in [
            ("wms_user_skey", "private-secret"),
            ("wms_setting_whs_v2", site),
            ("wms_user_id", account),
        ]
    ]


class Probe:
    desktop_transport = True

    def __init__(self, result=None):
        self.requests = []
        self.closed = threading.Event()
        self.result = result if result is not None else {"retcode": 0, "data": {"list": []}}

    def open(self, request, timeout):
        self.requests.append(request)
        assert request.get_method() == "GET"
        assert request.full_url.startswith(sessions.BASE + sessions.PATH)
        assert timeout == 20
        return io.BytesIO(json.dumps(self.result).encode())


class DesktopSessionsTests(unittest.TestCase):
    def setUp(self):
        sessions._SESSIONS.clear()
        self.token = sessions.request_owner.set("alice")
        self.env = patch.dict(
            os.environ, {"WMS_AUTH_MODE": "personal", "WMS_VNDL_COOKIE": "shared-secret"}
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()
        sessions.request_owner.reset(self.token)
        sessions._SESSIONS.clear()

    def connect(self, site="VNDL", account="123", transport=None, owner="alice"):
        transport = transport or Probe()
        return sessions.connect_desktop(
            owner, site, cookies(site, account), "WebView test agent", transport
        )

    def test_owner_and_warehouse_isolation_without_env_fallback(self):
        with self.assertRaises(ValueError):
            sessions.credentials("VNDL")
        self.connect()
        self.assertEqual(sessions.credentials("VNDL"), ("__desktop_session__", "", ""))
        identity = sessions.cache_identity("VNDL")
        self.assertNotIn("private-secret", json.dumps(sessions.status("alice")))
        self.assertNotIn(
            "private-secret",
            json.dumps(
                {
                    k: v
                    for k, v in sessions._SESSIONS[("alice", "VNDL")].items()
                    if k != "desktop_opener"
                }
            ),
        )
        token = sessions.request_owner.set("bob")
        try:
            with self.assertRaises(ValueError):
                sessions.credentials("VNDL")
        finally:
            sessions.request_owner.reset(token)
        with self.assertRaises(ValueError):
            sessions.credentials("VNDB")
        self.connect("VNDB")
        self.assertTrue(sessions.status("alice")["VNDL"]["connected"])
        self.connect(account="456")
        self.assertNotEqual(identity, sessions.cache_identity("VNDL"))
        sessions.disconnect("alice")
        self.assertFalse(sessions.status("alice")["VNDL"]["connected"])

    def test_probe_uses_only_read_endpoint_and_no_cookie_header(self):
        probe = Probe({"retcode": 0, "data": {"list": [{"whs_id": "VNDL"}]}})
        self.connect(transport=probe)
        self.assertEqual(len(probe.requests), 1)
        self.assertIsNone(probe.requests[0].get_header("Cookie"))
        self.assertIs(sessions.desktop_opener("VNDL"), probe)

    def test_live_probe_preserves_verified_transport_and_cache_identity(self):
        probe = Probe({"retcode": 0, "data": {"list": [{"whs_id": "VNDL"}]}})
        self.connect(transport=probe)
        identity = sessions.cache_identity("VNDL")
        self.assertEqual(sessions.probe_desktop("VNDL", probe), {"site": "VNDL", "retcode": 0})
        self.assertIs(sessions.desktop_opener("VNDL"), probe)
        self.assertEqual(sessions.cache_identity("VNDL"), identity)
        self.assertEqual(len(probe.requests), 2)

    def test_native_verification_matches_exact_owner_site_and_transport(self):
        probe = Probe()
        self.connect(transport=probe)
        self.assertTrue(sessions.desktop_matches("alice", "VNDL", probe))
        self.assertFalse(sessions.desktop_matches("bob", "VNDL", probe))
        self.assertFalse(sessions.desktop_matches("alice", "VNDB", probe))
        self.assertFalse(sessions.desktop_matches("alice", "VNDL", Probe()))
        sessions.detach_desktop(probe)
        self.assertFalse(sessions.desktop_matches("alice", "VNDL", probe))
        self.connect(transport=probe)
        probe.closed.set()
        self.assertFalse(sessions.desktop_matches("alice", "VNDL", probe))

    def test_failed_candidate_preserves_verified_warehouse(self):
        self.connect()
        with self.assertRaisesRegex(ValueError, "retcode=1001"):
            self.connect("VNDB", transport=Probe({"retcode": 1001}))
        self.assertTrue(sessions.status("alice")["VNDL"]["connected"])
        self.assertFalse(sessions.status("alice")["VNDB"]["connected"])
        self.connect()
        with self.assertRaisesRegex(ValueError, "kho khác"):
            self.connect(transport=Probe({"retcode": 0, "data": {"list": [{"whs_id": "VNDB"}]}}))
        self.assertTrue(sessions.status("alice")["VNDL"]["connected"])

    def test_cookie_scope_precedence_and_conflicting_selectors(self):
        snapshot = cookies("VNDB")
        snapshot.append(
            {
                "name": "wms_setting_whs_v2",
                "value": "VNDL",
                "domain": "wms.ssc.shopee.vn",
                "path": "/api/v2",
            }
        )
        self.assertEqual(sessions.cookie_context(snapshot)[0], "VNDL")
        snapshot.append(
            {"name": "setting_whs", "value": "VNDB", "domain": ".shopee.vn", "path": "/"}
        )
        with self.assertRaises(ValueError):
            sessions.cookie_context(snapshot)

    def test_default_warehouse_still_requires_probe(self):
        snapshot = [item for item in cookies() if item["name"] != "wms_setting_whs_v2"]
        sessions.connect_desktop("alice", "VNDL", snapshot, "agent", Probe())
        with self.assertRaises(ValueError):
            sessions.connect_desktop("alice", "VNDB", snapshot, "agent", Probe())
        self.assertTrue(sessions.status("alice")["VNDL"]["connected"])
        self.assertFalse(sessions.status("alice")["VNDB"]["connected"])

    def test_bad_cookie_and_user_agent_rejected(self):
        for mutation in [
            lambda c: c[0].update(domain="evil.example"),
            lambda c: c[0].update(value="x\r\nInjected: y"),
        ]:
            snapshot = cookies()
            mutation(snapshot)
            with self.assertRaises(ValueError):
                sessions.connect_desktop("alice", "VNDL", snapshot, "agent", Probe())
        with self.assertRaises(ValueError):
            sessions.connect_desktop("alice", "VNDL", cookies(), "bad\r\nagent", Probe())

    def test_probe_errors_and_closed_session(self):
        for error, message in [
            (HTTPError(sessions.BASE, 403, "forbidden", {}, None), "HTTP 403"),
            (URLError("secret-url"), "Kiểm tra mạng"),
        ]:
            with patch.object(Probe, "open", side_effect=error):
                with self.assertRaisesRegex(ValueError, message):
                    self.connect()
        with patch.object(Probe, "open", return_value=io.BytesIO(b"<html>login</html>")):
            with self.assertRaisesRegex(ValueError, "JSON"):
                self.connect()
        transport = Probe()
        self.connect(transport=transport)
        transport.closed.set()
        self.assertFalse(sessions.status("alice")["VNDL"]["connected"])

    def test_native_transport_outlives_local_ttl_without_heartbeat_or_relogin(self):
        transport = Probe()
        with patch.object(sessions.time, "monotonic", return_value=100):
            self.connect(transport=transport)
        # A daily bot may sit idle overnight. Browser/server checks still decide
        # whether the next request is authenticated; status must not discard it.
        with patch.object(sessions.time, "monotonic", return_value=100 + sessions.TTL * 3):
            self.assertTrue(sessions.status("alice")["VNDL"]["connected"])
            self.assertIs(sessions.desktop_opener("VNDL"), transport)
            self.assertEqual(sessions.credentials("VNDL"), ("__desktop_session__", "", ""))
        self.assertEqual(len(transport.requests), 1)
        transport.closed.set()
        self.assertFalse(sessions.status("alice")["VNDL"]["connected"])

    def test_legacy_non_native_fixture_still_expires(self):
        sessions._SESSIONS[("alice", "VNDL")] = {
            "cookie": "fixture-only",
            "csrf": "",
            "expires": 0,
        }
        with self.assertRaises(ValueError):
            sessions.desktop_opener("VNDL")


if __name__ == "__main__":
    unittest.main()
