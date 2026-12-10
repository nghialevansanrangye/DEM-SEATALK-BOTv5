import unittest
from unittest.mock import Mock, patch
from urllib.request import Request

import requests

from dem_bot.direct_wms import DirectWms, BASE
from dem_bot import wms_sessions


def verified_response(transport, *args, **kwargs):
    return {
        "retcode": 0,
        "data": {
            "user_id": transport.account,
            "whs_all": True,
            "list": [{"whs_id": transport.site}],
        },
    }


class DirectWmsTests(unittest.TestCase):
    @staticmethod
    def browser_config(site, *, account="123", token=None, basket=None):
        values = [
            ("wms_user_id", account),
            ("wms_user_skey", token or "test-" + site),
            ("wms_setting_whs_v2", site),
            ("setting_whs_v2", site),
            ("setting_whs", site),
        ]
        if basket is not None:
            values.append(("wms_device_id", basket))
        return {
            "browser_cookies": [
                dict(name=name, value=value, domain="ssc.shopee.vn", path="/", secure=True)
                for name, value in values
            ],
            "user_agent": "Chrome/test",
        }

    def test_explicit_browser_bundle_probes_and_keeps_distinct_warehouse_state(self):
        connection = self.connection()
        bundle = {
            site: self.browser_config(site, basket="RIB-" + site) for site in ("VNDL", "VNDB")
        }
        connection.payload_loader = lambda: {"warehouse_sessions": bundle}
        reads = []

        def read(transport, method, url, body=None):
            reads.append((transport.site, method, url))
            self.assertEqual(
                transport.session.cookies.get("wms_user_skey"), "test-" + transport.site
            )
            return verified_response(transport)

        with patch.object(DirectWms, "_json", autospec=True, side_effect=read):
            result = connection.connect()
            before = connection.snapshot()
            for site in ("VNDL", "VNDB", "VNDL", "VNDB"):
                with connection.scope(site):
                    child = connection._site_transports[site]
                    self.assertEqual(child.site, site)
                    self.assertEqual(child.session.cookies.get("wms_device_id"), "RIB-" + site)
                    for selector in wms_sessions._SELECTORS:
                        self.assertEqual(child.session.cookies.get(selector), site)
            self.assertEqual(connection.snapshot(), before)
        self.assertEqual(result["connected_sites"], ["VNDB", "VNDL"])
        self.assertEqual({site for site, _, _ in reads}, {"VNDB", "VNDL"})
        self.assertEqual(len(reads), 6)
        self.assertTrue(all(method == "GET" for _, method, url in reads))
        left, right = (connection._site_sessions[site] for site in ("VNDL", "VNDB"))
        self.assertIsNot(left.cookies, right.cookies)
        left.cookies.set("wms_user_skey", "rotated-l", domain="ssc.shopee.vn", path="/")
        self.assertEqual(right.cookies.get("wms_user_skey"), "test-VNDB")
        self.assertEqual(bundle["VNDL"]["browser_cookies"][1]["value"], "test-VNDL")

    def test_browser_bundle_rejects_wrong_site_or_mixed_accounts_before_read(self):
        missing_selector = self.browser_config("VNDL")
        missing_selector["browser_cookies"] = missing_selector["browser_cookies"][:2]
        for bundle in (
            {"VNDL": self.browser_config("VNDB")},
            {
                "VNDL": self.browser_config("VNDL"),
                "VNDB": self.browser_config("VNDB", account="456"),
            },
            {"VNDL": missing_selector},
            {},
            {"OTHER": self.browser_config("VNDL")},
            {"VNDL": None},
        ):
            with self.subTest(bundle_sites=list(bundle)):
                connection = self.connection()
                connection.payload_loader = lambda: {"warehouse_sessions": bundle}
                with patch.object(DirectWms, "_json") as read:
                    with self.assertRaises(ValueError):
                        connection.connect()
                    read.assert_not_called()
                self.assertFalse(connection.ready)

    def test_browser_bundle_one_failed_site_does_not_break_preserved_other_site(self):
        old = self.connection()
        old.payload_loader = lambda: {
            "warehouse_sessions": {
                "VNDB": self.browser_config("VNDB", token="old-b", basket="RIB-B")
            }
        }
        with patch.object(DirectWms, "_json", autospec=True, side_effect=verified_response):
            old.connect()
        new = self.connection()
        new.preserve_verified_from(old)
        new.payload_loader = lambda: {
            "warehouse_sessions": {"VNDL": self.browser_config("VNDL", token="expired-l")}
        }

        def read(transport, method, url, body=None):
            return (
                {"retcode": -224011, "data": {}}
                if transport.site == "VNDL"
                else verified_response(transport)
            )

        with patch.object(DirectWms, "_json", autospec=True, side_effect=read):
            result = new.connect()
        self.assertEqual(result["connected_sites"], ["VNDB"])
        self.assertEqual(new._site_sessions["VNDB"].cookies.get("wms_user_skey"), "old-b")
        self.assertEqual(new._site_sessions["VNDB"].cookies.get("wms_device_id"), "RIB-B")
        self.assertEqual(new._site_sessions["VNDL"].cookies.get("wms_user_skey"), "expired-l")
        self.assertTrue(new.ready)

    def test_browser_bundle_does_not_preserve_other_accounts_or_invent_missing_site(self):
        old = self.connection()
        old.payload_loader = lambda: {
            "warehouse_sessions": {"VNDB": self.browser_config("VNDB", account="123")}
        }
        new = self.connection()
        with patch.object(DirectWms, "_json", autospec=True, side_effect=verified_response):
            old.connect()
            new.preserve_verified_from(old)
            new.payload_loader = lambda: {
                "warehouse_sessions": {"VNDL": self.browser_config("VNDL", account="456")}
            }
            result = new.connect()
        self.assertEqual(result["connected_sites"], ["VNDL"])
        self.assertEqual(new.allowed, {"VNDL"})
        self.assertEqual(new.account, "456")
        with self.assertRaises(ValueError), new.scope("VNDB"):
            self.fail("missing warehouse must not be fabricated")

    def test_browser_probe_is_read_only_never_registered_and_closes_session(self):
        session = requests.Session()
        with (
            patch.object(session, "close") as close,
            patch.object(DirectWms, "_json", autospec=True, side_effect=verified_response) as read,
            patch.object(wms_sessions, "connect_verified_desktops") as register,
        ):
            result = DirectWms.probe_browser_session(
                "VNDL", self.browser_config("VNDL"), session_factory=lambda: session
            )
        self.assertEqual((result["site"], result["account"]), ("VNDL", "123"))
        self.assertEqual(result["config"]["user_agent"], "Chrome/test")
        self.assertEqual(read.call_args.args[1], "GET")
        register.assert_not_called()
        close.assert_called_once()

    def test_browser_probe_returns_rotated_cookie_jar_without_changing_source(self):
        session = requests.Session()
        original = self.browser_config("VNDL")

        def rotate(*args, **kwargs):
            session.cookies.set(
                "wms_user_skey",
                "rotated-l",
                domain="ssc.shopee.vn",
                path="/",
                secure=True,
                expires=2000000000,
            )
            session.cookies.set("csrftoken", "rotated-csrf", domain="ssc.shopee.vn", path="/")
            return {
                "retcode": 0,
                "data": {"user_id": "123", "whs_all": True, "list": [{"whs_id": "VNDL"}]},
            }

        with patch.object(DirectWms, "_json", side_effect=rotate):
            result = DirectWms.probe_browser_session(
                "VNDL", original, session_factory=lambda: session
            )
        cookies = {record["name"]: record for record in result["config"]["browser_cookies"]}
        self.assertEqual(cookies["wms_user_skey"]["value"], "rotated-l")
        self.assertEqual(cookies["wms_user_skey"]["expires"], 2000000000)
        self.assertTrue(cookies["wms_user_skey"]["secure"])
        self.assertEqual(cookies["csrftoken"]["value"], "rotated-csrf")
        self.assertEqual(original["browser_cookies"][1]["value"], "test-VNDL")

    def test_browser_probe_rejects_account_or_warehouse_changed_by_response(self):
        for name, value in [("wms_user_id", "456"), ("wms_setting_whs_v2", "VNDB")]:
            with self.subTest(cookie=name):
                session = requests.Session()

                def rotate(*args, **kwargs):
                    session.cookies.set(name, value, domain="ssc.shopee.vn", path="/")
                    return {"retcode": 0, "data": {}}

                with patch.object(DirectWms, "_json", side_effect=rotate):
                    with self.assertRaises(ValueError):
                        DirectWms.probe_browser_session(
                            "VNDL", self.browser_config("VNDL"), session_factory=lambda: session
                        )

    def test_browser_probe_failed_auth_is_closed_and_wrong_site_never_reads(self):
        session = requests.Session()
        with (
            patch.object(session, "close") as close,
            patch.object(DirectWms, "_json", return_value={"retcode": -224011, "data": {}}) as read,
        ):
            with self.assertRaises(wms_sessions.WmsSessionError):
                DirectWms.probe_browser_session(
                    "VNDB", self.browser_config("VNDB"), session_factory=lambda: session
                )
            close.assert_called_once()
            read.reset_mock()
            with self.assertRaises(ValueError):
                DirectWms.probe_browser_session("VNDB", self.browser_config("VNDL"))
            read.assert_not_called()

    def test_wms_logout_retcode_is_classified_as_expired_session(self):
        connection = self.connection()
        self.login(connection)
        with patch.object(connection, "_json", return_value={"retcode": -224011, "data": {}}):
            with self.assertRaises(wms_sessions.WmsSessionError) as caught:
                connection.probe_session("VNDL")
        self.assertTrue(wms_sessions.authentication_expired(caught.exception))

    def test_other_business_retcode_is_not_classified_as_logout(self):
        connection = self.connection()
        self.login(connection)
        with patch.object(connection, "_json", return_value={"retcode": -1234, "data": {}}):
            with self.assertRaises(wms_sessions.WmsSessionError) as caught:
                connection.probe_session("VNDL")
        self.assertFalse(wms_sessions.authentication_expired(caught.exception))

    def test_qc_preview_connection_is_independent_read_only_and_never_replaces_desktop(self):
        connection = self.connection()
        self.login(connection)
        with connection.qc_preview_session() as preview:
            self.assertIsNot(preview.session, connection.session)
            self.assertIsNot(preview.lock, connection.lock)
            self.assertEqual(preview.site, connection.site)
            preview.session.cookies.set("wms_device_id", "OTHER", domain="ssc.shopee.vn")
            self.assertIsNone(connection.session.cookies.get("wms_device_id"))
            with patch.object(preview, "_json", return_value={"retcode": 0}) as request:
                preview.ri_qc_request("riqc", "search_asn", params={"asn": "RIVNDL1"})
                preview.ri_qc_request(
                    "riqc", "scan_sku_id", params={"task_id": "QCVNDL1", "sku_id": "VNH0060173-0"}
                )
                request.assert_called_with(
                    "GET",
                    BASE
                    + "/api/apps/process/returninbound/riqc/scan_sku_id?task_id=QCVNDL1&sku_id=VNH0060173-0",
                    None,
                )
                for area, action in [
                    ("riqc", "save_qc_batch"),
                    ("judge", "confirm_judge"),
                    ("receiving", "save_received_item"),
                ]:
                    with self.assertRaises(ValueError):
                        preview.ri_qc_request(area, action, body={})
                self.assertEqual(request.call_count, 2)
        self.assertFalse(preview.ready)
        self.assertTrue(connection.ready)
        self.assertTrue(
            wms_sessions.desktop_matches(
                connection.owner, "VNDL", connection._site_transports["VNDL"]
            )
        )

    def test_inventory_403_retries_once_without_relogin(self):
        from urllib.error import HTTPError

        connection = self.connection()
        url = BASE + wms_sessions.PATH + "?count=1"
        with (
            patch.object(
                connection,
                "_request_once",
                side_effect=[HTTPError(url, 403, "denied", {}, None), b"{}"],
            ) as read,
            patch.object(connection.closed, "wait", return_value=False),
            patch.object(connection, "connect") as login,
        ):
            self.assertEqual(connection._request("GET", url), b"{}")
            self.assertEqual(read.call_count, 2)
            login.assert_not_called()

    def test_persistent_403_and_mutations_are_not_replayed(self):
        from urllib.error import HTTPError

        for method, path, expected in [
            ("GET", wms_sessions.PATH, 2),
            ("POST", "/api/apps/process/returninbound/riqc/save_qc_batch", 1),
        ]:
            connection = self.connection()
            url = BASE + path
            with (
                patch.object(
                    connection, "_request_once", side_effect=HTTPError(url, 403, "denied", {}, None)
                ) as request,
                patch.object(connection.closed, "wait", return_value=False),
            ):
                with self.assertRaises(HTTPError):
                    connection._request(method, url)
                self.assertEqual(request.call_count, expected)

    def test_failed_refresh_probe_retains_both_warehouses_and_baskets(self):
        connection = self.connection()
        self.login(connection)
        for site, session in connection._site_sessions.items():
            session.cookies.set("wms_device_id", "RIB-" + site, domain="ssc.shopee.vn")
        state = connection.snapshot()
        with patch.object(
            wms_sessions, "probe_desktop_identity", side_effect=ValueError("rejected")
        ):
            self.assertFalse(connection.refresh_session())
        self.assertEqual(connection.snapshot(), state)
        self.assertTrue(
            wms_sessions.desktop_matches(
                connection.owner, "VNDL", connection._site_transports["VNDL"]
            )
        )

    def test_failed_refresh_retains_live_jars_registration_and_other_features(self):
        connection = self.connection()
        self.login(connection)
        original = connection.session
        jars = connection._site_sessions
        connection.payload_loader = lambda: {"browser_cookies": []}
        with patch.object(
            wms_sessions, "probe_desktop_identity", side_effect=ValueError("rejected")
        ):
            self.assertFalse(connection.refresh_session())
        self.assertIs(connection.session, original)
        self.assertIs(connection._site_sessions, jars)
        self.assertTrue(connection.ready)
        self.assertTrue(
            wms_sessions.desktop_matches(
                connection.owner, "VNDL", connection._site_transports["VNDL"]
            )
        )

    def test_failed_candidate_cannot_detach_existing_transport(self):
        original = self.connection()
        self.login(original)
        replacement = self.connection()
        with patch.object(replacement, "_json", return_value={"error": 4}):
            with self.assertRaises(ValueError):
                replacement.connect()
        replacement.close()
        self.assertTrue(
            wms_sessions.desktop_matches(original.owner, "VNDL", original._site_transports["VNDL"])
        )
        self.assertTrue(original.ready)

    def test_nested_warehouse_operation_restores_outer_site_even_after_error(self):
        connection = self.connection()
        self.login(connection)
        with patch.object(wms_sessions, "probe_desktop"):
            for outer, inner in [("VNDL", "VNDB"), ("VNDB", "VNDL")]:
                with connection.scope(outer):
                    with self.assertRaisesRegex(ValueError, "inner failure"):
                        with connection.scope(inner):
                            self.assertEqual(connection._site_transports[inner].site, inner)
                            raise ValueError("inner failure")
                    self.assertEqual(connection._site_transports[outer].site, outer)
                    self.assertTrue(
                        wms_sessions.desktop_matches(
                            connection.owner, outer, connection._site_transports[outer]
                        )
                    )
                    self.assertEqual(
                        wms_sessions.cookie_context(connection._site_transports[outer].cookies())[
                            0
                        ],
                        outer,
                    )
        self.assertEqual(connection._scope_depth, 0)

    def test_rotated_login_cookie_does_not_overwrite_other_warehouse(self):
        connection = self.connection()
        self.login(connection)
        other = connection._site_sessions["VNDB"]
        other.cookies.set("wms_device_id", "RIBB", domain="ssc.shopee.vn")
        response = Mock(status_code=200)
        response.cookies = requests.cookies.RequestsCookieJar()
        for name, value in [
            ("wms_user_skey", "renewed"),
            ("wms_setting_whs_v2", "VNDL"),
            ("wms_device_id", "RIBA"),
        ]:
            response.cookies.set(name, value, domain="ssc.shopee.vn", path="/")
        response.iter_content.return_value = [b"{}"]
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch.object(connection.session, "request", return_value=response):
            connection._request("GET", BASE + "/test")
        self.assertEqual(other.cookies.get("wms_user_skey"), "secret")
        self.assertEqual(other.cookies.get("wms_device_id"), "RIBB")
        self.assertEqual(other.cookies.get("wms_setting_whs_v2"), "VNDB")

    def test_new_curl_preserves_other_verified_warehouse_token(self):
        old = self.connection()
        old_cookies = [
            dict(name=name, value=value, domain="ssc.shopee.vn", path="/", secure=True)
            for name, value in (
                ("wms_user_id", "123"),
                ("wms_user_skey", "old-vndb"),
                ("wms_setting_whs_v2", "VNDB"),
            )
        ]
        old.payload_loader = lambda: {"browser_cookies": old_cookies, "user_agent": "Chrome/test"}

        def old_probe(site, transport):
            if site == "VNDL":
                raise ValueError("unverified")

        with patch.object(wms_sessions, "probe_desktop", side_effect=old_probe):
            old.connect()
        new = self.connection()
        new_cookies = [
            dict(name=name, value=value, domain="ssc.shopee.vn", path="/", secure=True)
            for name, value in (
                ("wms_user_id", "123"),
                ("wms_user_skey", "new-vndl"),
                ("wms_setting_whs_v2", "VNDL"),
            )
        ]
        new.payload_loader = lambda: {"browser_cookies": new_cookies, "user_agent": "Chrome/test"}
        new.preserve_verified_from(old)

        def new_probe(site, transport):
            expected = "new-vndl" if site == "VNDL" else "old-vndb"
            self.assertEqual(transport.session.cookies.get("wms_user_skey"), expected)

        with patch.object(wms_sessions, "probe_desktop", side_effect=new_probe):
            result = new.connect()
        self.assertEqual(result["connected_sites"], ["VNDB", "VNDL"])

    def test_restore_verifies_account_and_keeps_independent_warehouse_jars(self):
        original = self.connection()
        self.login(original)
        state = original.snapshot()
        original.close()
        restored = self.connection()
        with patch.object(wms_sessions, "probe_desktop") as probe:
            restored.restore(state)
            self.assertEqual({call.args[0] for call in probe.call_args_list}, {"VNDL", "VNDB"})
            with restored.scope("VNDB"):
                self.assertEqual(
                    wms_sessions.cookie_context(restored._site_transports["VNDB"].cookies())[0],
                    "VNDB",
                )
        self.assertTrue(restored.ready)
        self.assertIsNot(
            restored._site_sessions["VNDL"].cookies, restored._site_sessions["VNDB"].cookies
        )

    def test_restore_rejects_probe_failure_and_wrong_account(self):
        original = self.connection()
        self.login(original)
        state = original.snapshot()
        restored = self.connection()
        with patch.object(wms_sessions, "probe_desktop", side_effect=ValueError("expired")):
            with self.assertRaises(ValueError):
                restored.restore(state)
        self.assertFalse(restored.ready)
        state["account"] = "different"
        with self.assertRaises(ValueError):
            self.connection().restore(state)

    def test_storage_error_does_not_turn_completed_work_into_failure(self):
        connection = self.connection()
        self.login(connection)
        connection.remember = Mock(side_effect=OSError("disk"))
        with connection.scope("VNDL"):
            pass
        connection.remember.assert_called_once()

    def test_qc_bridge_known_methods_and_scope(self):
        connection = self.connection()
        connection._ready = True
        connection.site = "VNDL"
        with patch.object(connection, "_json", return_value={"retcode": 0}) as api:
            connection.ri_qc_request(
                "riqc", "get_qc_sku_info", params={"task_id": "QC1", "sku_id": "12_34"}
            )
            api.assert_called_once_with(
                "GET",
                BASE
                + "/api/apps/process/returninbound/riqc/get_qc_sku_info?task_id=QC1&sku_id=12_34",
                None,
            )
            api.reset_mock()
            connection.ri_qc_request("receiving", "save_received_item", body={"qty": 1})
            api.assert_called_once_with(
                "POST",
                BASE + "/api/apps/process/returninbound/receiving/save_received_item",
                {"qty": 1},
            )
            for area, action, kwargs in (
                ("receiving", "close_device", {"body": {}}),
                ("judge", "confirm_judge", {}),
                ("riqc", "get_qc_work_list", {"body": {}}),
                ("../other", "scan_sheet_id", {}),
            ):
                with self.assertRaises(ValueError):
                    connection.ri_qc_request(area, action, **kwargs)
            connection.site = "OTHER"
            with self.assertRaises(ValueError):
                connection.ri_qc_request("judge", "check_is_all_judged")

    def test_basket_list_reads_search_device_for_both_warehouses(self):
        connection = self.connection()
        connection._ready = True
        connection.site = "VNDL"
        connection.session.cookies.set("wms_device_id", "OLD", domain=".ssc.shopee.vn", path="/")
        with patch.object(connection, "_json", return_value={"retcode": 0}):
            for basket in ("RIBGOOD", "RIBDAME", "RIBGOOD"):
                connection.ri_qc_request("receiving", "scan_device_id", body={"device_id": basket})
                self.assertEqual(
                    [c.value for c in connection.session.cookies if c.name == "wms_device_id"],
                    [basket],
                )
        for site in ("VNDB", "VNDL"):
            with self.subTest(site=site):
                connection = self.connection()
                connection._ready = True
                connection.site = site
                with patch.object(connection, "_json", return_value={"retcode": 0}) as api:
                    connection.ri_putaway("list", "rib00122", page=2)
                    api.assert_called_once_with(
                        "GET",
                        BASE + "/api/apps/process/returninbound/ristandardputaway/"
                        "search_device_id?device_id=RIB00122&pageno=2&count=2000",
                    )

    def test_putaway_uses_exact_payload_and_rejects_wrong_warehouse(self):
        connection = self.connection()
        connection._ready = True
        connection.site = "VNDB"
        with patch.object(connection, "_json", return_value={"retcode": 0}) as api:
            connection.ri_putaway(
                "submit", "RIB00302", sku="123_456", location="VNDB-DBC-01-02-11-01", qty=1
            )
            self.assertEqual(
                api.call_args.args,
                (
                    "POST",
                    BASE
                    + "/api/apps/process/returninbound/ristandardputaway/submit_standard_putaway",
                    {
                        "device_id": "rib00302",
                        "sku_id": "123_456",
                        "location_id": "VNDB-DBC-01-02-11-01",
                        "suggest_location": "",
                        "suggest_location_info": [],
                        "putaway_quantity": 1,
                        "is_timeout": 0,
                    },
                ),
            )
            with self.assertRaises(ValueError):
                connection.ri_putaway(
                    "submit", "RIB00302", sku="123_456", location="VNDL-DBC-01-02-11-01", qty=1
                )
            api.assert_called_once()

    def test_browser_login_never_posts_password_or_nonce(self):
        connection = self.connection()
        with patch.object(connection, "_json") as request:
            self.login(connection)
        request.assert_not_called()
        self.assertEqual(connection.user_agent, "Chrome/test")

    def connection(self):
        connection = DirectWms("test-direct", lambda: {"username": "test", "password": "secret"})
        self.addCleanup(connection.close)
        return connection

    def login(self, connection):
        cookies = [
            dict(name=name, value=value, domain="ssc.shopee.vn", path="/", secure=True)
            for name, value in [
                ("wms_user_id", "123"),
                ("wms_user_skey", "secret"),
                ("wms_setting_whs_v2", "VNDL"),
                ("setting_whs", "VNDL"),
            ]
        ]
        connection.payload_loader = lambda: {
            "browser_cookies": cookies,
            "user_agent": "Chrome/test",
        }
        with patch.object(wms_sessions, "probe_desktop", return_value={"retcode": 0}):
            connection.connect()

    def test_browser_import_and_independent_warehouse_cookies_no_switch_api(self):
        connection = self.connection()
        self.login(connection)
        with patch.object(connection, "_json") as api, patch.object(wms_sessions, "probe_desktop"):
            for site in ("VNDB", "VNDL", "VNDB"):
                with connection.scope(site):
                    self.assertEqual(
                        wms_sessions.cookie_context(connection._site_transports[site].cookies())[0],
                        site,
                    )
            api.assert_not_called()
        self.assertIsNot(
            connection._site_sessions["VNDB"].cookies, connection._site_sessions["VNDL"].cookies
        )
        self.assertEqual(connection._site_sessions["VNDL"].cookies.get("setting_whs"), "VNDL")

    def test_browser_session_import_succeeds(self):
        connection = self.connection()
        self.login(connection)
        self.assertTrue(connection.ready)
        self.assertEqual(connection.account, "123")

    def test_failed_probe_does_not_advertise_wrong_warehouse(self):
        connection = self.connection()
        self.login(connection)
        connection._verified_sites.discard("VNDB")
        wms_sessions.detach_desktop(connection._site_transports.pop("VNDB"))
        with patch.object(wms_sessions, "probe_desktop", side_effect=ValueError("wrong warehouse")):
            with self.assertRaises(ValueError), connection.scope("VNDB"):
                self.fail("must not enter operation")
        self.assertTrue(connection.ready)
        self.assertEqual(connection.site, "VNDL")
        self.assertTrue(wms_sessions.status("test-direct")["VNDL"]["connected"])
        self.assertFalse(wms_sessions.status("test-direct")["VNDB"]["connected"])

    def test_unavailable_browser_refresh_does_not_destroy_existing_cookies(self):
        connection = self.connection()
        self.login(connection)
        original = connection.session
        connection.payload_loader = Mock(side_effect=ValueError("nonce consumed"))
        with patch.object(wms_sessions, "probe_desktop_identity"):
            self.assertTrue(connection.refresh_session())
        connection.payload_loader.assert_not_called()
        self.assertIs(connection.session, original)
        self.assertTrue(connection.ready)
        self.assertTrue(wms_sessions.status("test-direct")["VNDL"]["connected"])

    def test_legacy_password_or_nonce_configuration_is_rejected_without_network(self):
        for config in ({"nonce": "old"}, {"username": "old", "password": "old"}):
            connection = self.connection()
            connection.payload_loader = lambda: config
            with patch.object(connection, "_request") as api:
                with self.assertRaises(ValueError):
                    connection.connect()
                api.assert_not_called()

    def test_csrf_cookie_and_no_redirects(self):
        connection = self.connection()
        connection.session.cookies.set("csrftoken", "csrf-value", domain="wms.ssc.shopee.vn")
        response = Mock(status_code=200)
        response.cookies = requests.cookies.RequestsCookieJar()
        response.iter_content.return_value = [b"{}"]
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch.object(connection.session, "request", return_value=response) as request:
            connection._request("GET", BASE + "/test")
        self.assertEqual(request.call_args.kwargs["headers"]["X-CSRFToken"], "csrf-value")
        self.assertFalse(request.call_args.kwargs["allow_redirects"])

    def test_untrusted_url_never_receives_credentials(self):
        connection = self.connection()
        with patch.object(connection, "_request") as request:
            with self.assertRaises(ValueError):
                connection.open(Request("https://example.com" + wms_sessions.PATH))
            request.assert_not_called()

    def test_asn_payload_and_export_not_retried(self):
        connection = self.connection()
        self.login(connection)
        with patch.object(connection, "_request", return_value=b'{"retcode":0}') as request:
            connection.ri_report("search_asn", tracking="SPXVN123", page=1)
            self.assertEqual(request.call_args.kwargs["body"]["lm_tracking_number"], "SPXVN123")
        with patch.object(connection, "_request", side_effect=ValueError("timeout")) as request:
            with self.assertRaises(ValueError):
                connection.ri_report("create", start=1, end=2592001)
            self.assertEqual(request.call_count, 1)

    def test_refresh_is_throttled(self):
        connection = self.connection()
        self.login(connection)
        with patch.object(
            wms_sessions, "probe_desktop_identity", side_effect=ValueError("rejected")
        ) as login:
            self.assertFalse(connection.refresh_session())
            self.assertFalse(connection.refresh_session())
            self.assertEqual(login.call_count, 1)

    def test_both_warehouses_verified_concurrently_with_fixed_cookie_jars(self):
        import threading

        connection = self.connection()
        self.login(connection)
        barrier = threading.Barrier(2)
        seen = []

        def verify(site, transport):
            barrier.wait(timeout=3)
            seen.append((site, transport.site, wms_sessions.cookie_context(transport.cookies())[0]))

        with patch.object(wms_sessions, "probe_desktop", side_effect=verify):
            connection.connect()
        self.assertEqual(set(seen), {("VNDB", "VNDB", "VNDB"), ("VNDL", "VNDL", "VNDL")})
        with patch.object(wms_sessions, "probe_desktop") as probe:
            with connection.scope("VNDB"):
                pass
            with connection.scope("VNDL"):
                pass
            probe.assert_not_called()

    def test_verified_warehouse_scopes_can_overlap_without_switching_cookies(self):
        import threading

        connection = self.connection()
        self.login(connection)
        barrier = threading.Barrier(2)
        seen = []
        errors = []

        def read(site):
            token = wms_sessions.request_owner.set(connection.owner)
            try:
                with connection.scope(site):
                    child = wms_sessions.desktop_opener(site)
                    seen.append((site, child.site, wms_sessions.cookie_context(child.cookies())[0]))
                    barrier.wait(timeout=5)
            except Exception as error:
                errors.append(error)
            finally:
                wms_sessions.request_owner.reset(token)

        workers = [threading.Thread(target=read, args=(site,)) for site in ("VNDB", "VNDL")]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=7)
        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        self.assertEqual(set(seen), {("VNDB", "VNDB", "VNDB"), ("VNDL", "VNDL", "VNDL")})

    def test_one_forbidden_warehouse_does_not_block_other(self):
        from urllib.error import HTTPError

        connection = self.connection()
        self.login(connection)

        def verify(site, transport):
            if site == "VNDL":
                raise HTTPError(BASE, 403, "denied", {}, None)

        with patch.object(wms_sessions, "probe_desktop", side_effect=verify):
            result = connection.connect()
            self.assertEqual(result["site"], "VNDB")
            self.assertEqual(result["connected_sites"], ["VNDB"])
            self.assertTrue(connection.ready)
            state = wms_sessions.status(connection.owner)
            self.assertTrue(state["VNDB"]["connected"])
            self.assertFalse(state["VNDL"]["connected"])
            self.assertFalse(state["VNDL"]["can_switch"])
            with self.assertRaises(HTTPError), connection.scope("VNDL"):
                self.fail("unverified warehouse")

    def probe_connection(self):
        connection = self.connection()
        connection.site, connection.account = "VNDL", "123"
        for cookie in self.browser_config("VNDL")["browser_cookies"]:
            connection.session.cookies.set(
                cookie["name"], cookie["value"], domain=cookie["domain"], path=cookie["path"]
            )
        return connection

    def test_direct_probe_verifies_identity_and_warehouse_with_read_only_requests(self):
        connection = self.probe_connection()
        with patch.object(
            connection, "_json", side_effect=lambda *args: verified_response(connection)
        ) as request:
            result = connection.probe_session("VNDL")
        self.assertTrue(result["warehouse_context_verified"])
        self.assertEqual(request.call_count, 3)
        self.assertTrue(all(call.args[0] == "GET" for call in request.call_args_list))

    def test_report_forbidden_uses_warehouse_specific_read(self):
        from urllib.error import HTTPError

        connection = self.probe_connection()
        with patch.object(
            connection,
            "_json",
            side_effect=[
                verified_response(connection),
                HTTPError(BASE, 403, "denied", {}, None),
                {"retcode": 0, "data": {"list": [{"whs_id": "VNDL"}]}},
            ],
        ) as request:
            self.assertEqual(connection.probe_session("VNDL")["site"], "VNDL")
        self.assertEqual(request.call_count, 3)
        self.assertNotIn("location_id=", request.call_args.args[1])

    def test_probe_rejects_wrong_account_grant_or_returned_warehouse(self):
        connection = self.probe_connection()
        for replies in (
            [{"retcode": 0, "data": {"user_id": "456", "whs_all": True}}],
            [{"retcode": 0, "data": {"user_id": "123", "whs_id_country": [{"whs_id": "VNDB"}]}}],
            [
                verified_response(connection),
                {"retcode": 0, "data": {}},
                {"retcode": 0, "data": {"list": [{"whs_id": "VNDB"}]}},
            ],
        ):
            with (
                self.subTest(replies=replies),
                patch.object(connection, "_json", side_effect=replies),
            ):
                with self.assertRaises(ValueError):
                    connection.probe_session("VNDL")
