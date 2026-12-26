import unittest
from unittest.mock import patch
from dem_bot import handover_spx
from dem_bot.spx_login import cookie_config
from dem_bot.spx_session import SpxError, SpxLoginRequired, SpxRequestRejected, parse_curl


class LoginTests(unittest.TestCase):
    def test_new_session_retries_only_unresolved_orders(self):
        with (patch.object(handover_spx, '_query', side_effect=[
            SpxLoginRequired('expired'),
            {'SPXVN1': {'state': 'returned'}, 'SPXVN2': {'state': 'unknown'}},
            {'SPXVN2': {'state': 'other'}}
        ]) as query, patch('dem_bot.spx_login.login'), patch.object(handover_spx.time, 'sleep')):
            result = handover_spx.query('.', ['SPXVN1', 'SPXVN2'])
            self.assertEqual(result['SPXVN1']['state'], 'returned')
            self.assertEqual(result['SPXVN2']['state'], 'other')
            self.assertEqual(query.call_args.args[1], ['SPXVN2'])

    def test_post_login_unknown_retries_are_bounded(self):
        unknown = {'SPXVN1': {'state': 'unknown'}}
        with (patch.object(handover_spx, '_query', side_effect=[
            SpxLoginRequired('expired'), unknown, unknown, unknown
        ]) as query, patch('dem_bot.spx_login.login') as login, patch.object(handover_spx.time, 'sleep')):
            self.assertEqual(handover_spx.query('.', ['SPXVN1']), unknown)
            self.assertEqual(query.call_count, 4)
            login.assert_called_once()

    def test_403_opens_login_then_retries_once(self):
        with (
            patch.object(
                handover_spx, "_query", side_effect=[SpxRequestRejected("HTTP 403"), {"x": "ok"}]
            ) as query,
            patch("dem_bot.spx_login.login") as login,
        ):
            self.assertEqual(handover_spx.query(".", ["SPXVN123B"]), {"x": "ok"})
            login.assert_called_once_with(".", "SPXVN123B")
            self.assertEqual(query.call_count, 2)

    def test_persistent_403_does_not_reopen_browser(self):
        with (
            patch.object(
                handover_spx, "_query", side_effect=SpxRequestRejected("HTTP 403")
            ) as query,
            patch("dem_bot.spx_login.login") as login,
        ):
            with self.assertRaisesRegex(SpxRequestRejected, "HTTP 403"):
                handover_spx.query(".", ["SPXVN123B"])
            self.assertEqual(query.call_count, 2)
            login.assert_called_once()

    def test_only_spx_cookies_are_kept(self):
        cookies = [
            {"name": name, "value": "test", "domain": ".spx.shopee.vn", "path": "/"}
            for name in ("spx_uk", "spx_uid", "csrftoken")
        ]
        cookies.append({"name": "google_secret", "value": "hidden", "domain": ".google.com"})
        config = cookie_config(cookies, "test-agent")
        self.assertNotIn("google_secret", config["cookie"])
        self.assertNotIn("x-sap-sec", config["headers"])

    def test_auth_failure_refreshes_only_once(self):
        with (
            patch.object(
                handover_spx, "_query", side_effect=[SpxLoginRequired("expired"), {"x": "ok"}]
            ) as query,
            patch("dem_bot.spx_login.login") as login,
        ):
            self.assertEqual(handover_spx.query(".", ["SPXVN123B"]), {"x": "ok"})
            login.assert_called_once_with(".", "SPXVN123B")
            self.assertEqual(query.call_count, 2)

    def test_rejected_new_session_does_not_loop(self):
        with (
            patch.object(handover_spx, "_query", side_effect=SpxLoginRequired("expired")) as query,
            patch("dem_bot.spx_login.login") as login,
        ):
            with self.assertRaises(SpxLoginRequired):
                handover_spx.query(".", ["SPXVN123B"])
            self.assertEqual(query.call_count, 2)
            login.assert_called_once()

    def test_parse_curl_drops_ephemeral_waf_headers_and_derives_device_id(self):
        curl = (
            "curl --url 'https://spx.shopee.vn/api/fleet_order/order/tracking_list/search' "
            "-H 'app: FMS Portal' -H 'user-agent: Mozilla/5.0' "
            "-H 'pg-i: ephemeral' -H 'x-sap-ri: ephemeral' -H 'x-sap-sec: ephemeral' "
            "-H 'x-csrftoken: csrf' "
            "-b 'spx_uk=uk; spx_uid=1; csrftoken=csrf; spx-admin-device-id=dev-1' "
            "--data-raw '{\"count\":24}'"
        )
        config = parse_curl(curl)
        self.assertEqual(config["headers"]["device-id"], "dev-1")
        self.assertEqual(config["headers"]["app"], "FMS Portal")
        self.assertNotIn("pg-i", config["headers"])
        self.assertNotIn("x-sap-ri", config["headers"])
        self.assertNotIn("x-sap-sec", config["headers"])
        self.assertNotIn("x-csrftoken", config["headers"])
        with self.assertRaises(SpxError):
            parse_curl("curl --url 'https://example.com/api' -b 'spx_uk=1; spx_uid=2; csrftoken=3'")
