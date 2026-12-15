from http.cookiejar import CookieJar
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

from dem_bot.local_ui import DesktopAccess
from dem_bot.process_lock import DataDirectoryLock
from dem_bot.runtime import BotRuntime


class FakeWorker:
    def __init__(self, *args):
        self.args = args
        self.stop_event = threading.Event()
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.stop_event.wait, daemon=True)
        self.thread.start()
        return self

    def stop(self, timeout=5):
        self.stop_event.set()
        self.thread.join(timeout)
        return not self.thread.is_alive()


class FakeReceiver(FakeWorker):
    def status(self):
        return {"state": "connected", "detail": "Sẵn sàng nhận check gap."}


class RuntimeTests(unittest.TestCase):
    def test_local_ai_settings_proposal_clear_and_account_change(self):
        from dem_bot.commands import default_registry

        self.services.registry = default_registry()
        self.assertTrue(self.runtime.ai_settings("save", {"enabled": True, "model": "local"})["ok"])
        self.runtime.conversation.complete = Mock(return_value={
            "command": "sheet VNDL 12/12/2026", "question": ""})
        with patch("dem_bot.wms_sessions.status", return_value={"VNDL": {"account": "a"}}) as status:
            self.assertEqual(self.runtime.execute("Lấy dữ liệu kho L ngày 12/12/2026 nhé")["code"], "ai_review")
            self.services.execute.assert_not_called()
            status.return_value = {"VNDL": {"account": "b"}}
            self.assertFalse(self.runtime.execute("đúng")["ok"])
            self.services.execute.assert_not_called()
            self.runtime.execute("Lấy dữ liệu kho L ngày 12/12/2026 nhé")
            self.runtime.clear_conversation()
            self.assertFalse(self.runtime.execute("đúng")["ok"])
            self.runtime.execute("Lấy dữ liệu kho L ngày 12/12/2026 nhé")
            self.runtime.execute("đúng")
            self.services.execute.assert_called_once_with("sheet VNDL 12/12/2026")

    def test_settings_check_does_not_execute_business_services(self):
        with patch("dem_bot.local_ai.complete", return_value={"command": "", "question": " OK "}):
            self.assertTrue(self.runtime.ai_settings("check")["ok"])
        self.services.execute.assert_not_called()
        self.assertFalse(self.runtime.ai_settings("save", {"enabled": True, "model": "model:cloud"})["ok"])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        public = self.root / "public"
        public.mkdir()
        (public / "index.html").write_text("<title>__DEM_WINDOW_TITLE__</title><h1>bot</h1>")
        (public / "bot.js").write_text("window.bot = true;")
        (public / "bot.css").write_text("body{}")
        self.services = Mock()
        self.services.status.return_value = {"jobs": []}
        self.services.execute.return_value = {"ok": True}
        self.runtime = BotRuntime(
            self.root,
            services_factory=Mock(return_value=self.services),
            worker_factory=FakeWorker,
            receiver_factory=FakeReceiver,
        )
        self.addCleanup(self.runtime.stop)

    def start(self):
        try:
            return self.runtime.start()
        except PermissionError as error:
            self.skipTest("Local sockets are restricted by the test sandbox: " + str(error))

    def browser(self):
        browser = build_opener(HTTPCookieProcessor(CookieJar()))
        with browser.open(self.runtime.access.open_url()) as response:
            response.read()
        return browser

    def api_request(self, browser, path, payload, **headers):
        request_headers = {
            "Content-Type": "application/json",
            "Origin": self.runtime.origin,
            **headers,
        }
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        return browser.open(
            Request(
                self.runtime.origin + path,
                data=data,
                headers=request_headers,
                method="POST",
            )
        )

    def test_bootstrap_ticket_is_one_use_and_routes_require_private_cookie(self):
        runtime = self.start()
        browser = build_opener(HTTPCookieProcessor(CookieJar()))
        ticket = runtime.access.open_url()
        with browser.open(ticket) as response:
            self.assertNotIn(b'id="demBotFrame"', response.read())
        runtime.access.bot_window_title = "DEM Bot standalone"
        with browser.open(runtime.access.open_url("bot")) as response:
            bot_page = response.read()
            self.assertIn(b'id="demMode"', bot_page)
            self.assertIn(b"chat-mode.js", bot_page)
            self.assertNotIn(b"__DEM_WINDOW_TITLE__", bot_page)
            self.assertEqual(response.geturl(), runtime.origin + "/?mode=chat")
        with self.assertRaises(ValueError):
            runtime.access.open_url("invalid")
        with browser.open(runtime.origin + "/bot.js") as response:
            self.assertIn(b"window.bot", response.read())
        for url in (ticket, runtime.origin + "/../data/bot.sqlite3", runtime.origin + "/missing"):
            with self.assertRaises(HTTPError):
                browser.open(url)
        with self.assertRaises(HTTPError) as caught:
            build_opener().open(runtime.origin + "/")
        self.assertEqual(caught.exception.code, 403)
        for headers in ({"Origin": "https://example.com"}, {"Host": "localhost:9999"}):
            with self.assertRaises(HTTPError) as caught:
                browser.open(Request(runtime.origin + "/", headers=headers))
            self.assertEqual(caught.exception.code, 403)

    def test_workbench_wms_controls_delegate_to_the_existing_desktop_controller(self):
        runtime = self.runtime

        class FakeDesktopController:
            def __init__(self):
                self.runtime = runtime
                self.calls = []

            def dispatch_api(self, method, args):
                return {"ok": True, "method": method}

            def login_wms(self):
                self.calls.append("login")
                return {"ok": True, "message": "WMS opened"}

            def connect_wms(self):
                self.calls.append("connect")
                return {"ok": True, "site": "VNDB"}

        controller = FakeDesktopController()
        runtime.access.api_handler = controller.dispatch_api
        runtime = self.start()
        browser = self.browser()

        with browser.open(runtime.origin + "/api/wms/session/status") as response:
            status = json.load(response)
        self.assertEqual(status["mode"], "personal")
        self.assertEqual(set(status["sites"]), {"VNDB", "VNDL"})

        with self.api_request(browser, "/api/wms/session/login", {}) as response:
            self.assertTrue(json.load(response)["ok"])
        with self.api_request(browser, "/api/wms/session/connect", {}) as response:
            self.assertEqual(json.load(response)["site"], "VNDB")
        self.assertEqual(controller.calls, ["login", "connect"])

        from dem_tool import server as tool_server

        self.assertNotIn(("GET", "/api/tickets"), tool_server.Handler.ROUTES)
        self.assertNotIn(("POST", "/api/tickets"), tool_server.Handler.ROUTES)
        self.assertNotIn(("POST", "/api/wms/nrp-location"), tool_server.Handler.ROUTES)
        with browser.open(runtime.origin + "/") as response:
            workbench = response.read()
        self.assertNotIn(b'id="demBotFrame"', workbench)
        self.assertIn(b'id="closeWorkspace"', workbench)
        self.assertNotIn("Phi\u1ebfu ch\u1edd x\u1eed l\u00fd".encode(), workbench)
        with self.assertRaises(HTTPError) as caught:
            browser.open(runtime.origin + "/api/tickets")
        self.assertEqual(caught.exception.code, 404)
        for path in ("/ticket-form.html", "/mti", "/ib", "/ob", "/iv"):
            with self.subTest(path=path), self.assertRaises(HTTPError) as caught:
                browser.open(runtime.origin + path)
            self.assertEqual(caught.exception.code, 404)

        # Removed DEM BF lookup must no longer expose its API.
        with self.assertRaises(HTTPError) as caught:
            self.api_request(browser, "/api/wms/search", {"site": "VNDL"})
        self.assertEqual(caught.exception.code, 404)

    def test_private_post_api_requires_bootstrap_cookie_exact_origin_and_host(self):
        runtime = self.start()
        calls = []
        runtime.access.api_handler = lambda method, args: (
            calls.append((method, args)) or {"ok": True, "method": method}
        )
        browser = self.browser()

        with self.api_request(browser, "/desktop/api/status", {"args": []}) as response:
            self.assertEqual(json.load(response), {"ok": True, "method": "status"})
        self.assertEqual(calls, [("status", [])])

        attempts = (
            (build_opener(), {"Origin": runtime.origin}),
            (browser, {"Origin": "https://example.com"}),
            (browser, {"Origin": runtime.origin, "Host": "localhost:9999"}),
        )
        for opener, headers in attempts:
            request = Request(
                runtime.origin + "/desktop/api/status",
                data=b'{"args": []}',
                headers={"Content-Type": "application/json", **headers},
                method="POST",
            )
            with self.assertRaises(HTTPError) as caught:
                opener.open(request)
            self.assertEqual(caught.exception.code, 403)
        self.assertEqual(calls, [("status", [])])

    def test_arriving_uses_private_api_and_own_database(self):
        gateway = Mock()
        gateway.account.return_value = "offline-account"
        runtime = self.start()
        runtime.access.api_handler = lambda method, args: runtime.arriving(*args)
        browser = self.browser()
        payload = {
            "args": [
                "add",
                {"codes": ["SPXVN123456A"], "site": "VNDL", "quality": "Good", "carrier": "SPX"},
            ]
        }
        with patch("dem_bot.arriving_wms.ArrivingGateway", return_value=gateway):
            with self.api_request(browser, "/desktop/api/arriving", payload) as response:
                result = json.load(response)
            self.assertTrue(result["ok"])
            self.assertEqual(result["rows"][0]["code"], "SPXVN123456A")
            self.assertTrue((runtime.data_dir / "arriving.sqlite3").is_file())
            self.services.execute.assert_not_called()
            gateway.scope.assert_not_called()
            for name in ("arriving-mode.js", "arriving-mode.css"):
                with browser.open(runtime.origin + "/" + name) as response:
                    self.assertEqual(response.status, 200)
            with self.assertRaises(HTTPError) as caught:
                self.api_request(build_opener(), "/desktop/api/arriving", payload)
            self.assertEqual(caught.exception.code, 403)

    def test_post_api_has_fixed_allowlist_and_rejects_malformed_payloads(self):
        runtime = self.start()
        runtime.access.api_handler = Mock(return_value={"ok": True})
        browser = self.browser()

        for path in (
            "/desktop/api/not_a_method",
            "/desktop/api/status?debug=1",
            "/desktop/api/",
        ):
            with self.assertRaises(HTTPError) as caught:
                self.api_request(browser, path, {"args": []})
            self.assertEqual(caught.exception.code, 404)

        invalid = (
            b"not-json",
            b"[]",
            b'{"args": "status"}',
            b'{"args": [], "extra": true}',
            json.dumps({"args": [1, 2, 3, 4, 5]}).encode("utf-8"),
            b"x" * 16385,
        )
        for payload in invalid:
            with self.assertRaises(HTTPError) as caught:
                self.api_request(browser, "/desktop/api/status", payload)
            self.assertEqual(caught.exception.code, 400)
            self.assertEqual(
                json.load(caught.exception),
                {"ok": False, "error": "Yêu cầu không hợp lệ."},
            )

        with self.assertRaises(HTTPError) as caught:
            self.api_request(
                browser,
                "/desktop/api/status",
                {"args": []},
                **{"Content-Type": "text/plain"},
            )
        self.assertEqual(caught.exception.code, 400)
        runtime.access.api_handler.assert_not_called()

    def test_post_api_hides_handler_failures_and_title_is_html_escaped(self):
        runtime = self.start()
        runtime.access.window_title = 'DEM <Bot> "private"'
        runtime.access.api_handler = Mock(side_effect=RuntimeError("secret-cookie-value"))
        browser = self.browser()

        with browser.open(runtime.origin + "/") as response:
            page = response.read().decode("utf-8")
        self.assertIn("DEM &lt;Bot&gt; &quot;private&quot;", page)
        self.assertNotIn('DEM <Bot> "private"', page)

        with self.api_request(browser, "/desktop/api/status", {"args": []}) as response:
            body = response.read().decode("utf-8")
        self.assertEqual(
            json.loads(body),
            {"ok": False, "error": "Chưa hoàn tất thao tác trong bot."},
        )
        self.assertNotIn("secret-cookie-value", body)

        runtime.access.api_handler = None
        with self.assertRaises(HTTPError) as caught:
            self.api_request(browser, "/desktop/api/status", {"args": []})
        self.assertEqual(caught.exception.code, 503)
        self.assertEqual(
            json.load(caught.exception),
            {"ok": False, "error": "Bot chưa sẵn sàng."},
        )

    def test_command_receiver_and_worker_belong_to_independent_runtime(self):
        runtime = self.start()
        self.assertEqual(runtime.worker.args[:2], (runtime.db, runtime.data_dir))
        self.assertEqual(runtime.receiver.args, (runtime.db, runtime.data_dir, "local-bot"))
        self.assertEqual(runtime.status()["bot"], {"jobs": []})
        self.assertEqual(runtime.status()["seatalk_commands"]["state"], "connected")
        self.assertFalse(hasattr(runtime, "schedule_thread"))
        self.assertEqual(runtime.execute("check gap"), {"ok": True})
        self.services.execute.assert_called_once_with("check gap")
        runtime.stop()
        self.assertFalse(runtime.worker.thread.is_alive())
        self.assertFalse(runtime.receiver.thread.is_alive())
        with self.assertRaises(RuntimeError):
            runtime.start()
        lock = DataDirectoryLock(runtime.data_dir)
        lock.close()

    def test_receiver_stops_before_worker(self):
        runtime = self.start()
        order = []
        receiver_stop, worker_stop = runtime.receiver.stop, runtime.worker.stop
        runtime.receiver.stop = lambda timeout: (order.append("receiver"), receiver_stop(timeout))[
            1
        ]
        runtime.worker.stop = lambda timeout: (order.append("worker"), worker_stop(timeout))[1]
        runtime.stop()
        self.assertEqual(order, ["receiver", "worker"])

    def test_failed_receiver_start_releases_worker_socket_and_data_lock(self):
        self.runtime._receiver_factory = Mock(side_effect=RuntimeError("receiver startup"))
        try:
            with self.assertRaisesRegex(RuntimeError, "receiver startup"):
                self.runtime.start()
        except PermissionError as error:
            self.skipTest("Local sockets are restricted by the test sandbox: " + str(error))
        self.assertFalse(self.runtime.worker.thread.is_alive())
        self.assertEqual(self.runtime.web.fileno(), -1)
        lock = DataDirectoryLock(self.runtime.data_dir)
        lock.close()

    def test_single_instance_and_input_validation(self):
        with self.assertRaises(RuntimeError):
            DataDirectoryLock(self.runtime.data_dir)
        for value in (None, "", " " * 4, "x" * 513):
            self.assertFalse(self.runtime.execute(value)["ok"])
        self.services.execute.assert_not_called()

    def test_lock_stays_held_until_slow_outgoing_request_finishes(self):
        runtime = self.start()
        slow = threading.Event()
        runtime.worker.stop_event.set()
        runtime.worker.thread.join()
        runtime.worker.stop_event = threading.Event()
        runtime.worker.thread = threading.Thread(target=slow.wait, daemon=True)
        runtime.worker.thread.start()
        runtime.worker.stop = Mock(return_value=False)
        runtime.stop()
        with self.assertRaises(RuntimeError):
            DataDirectoryLock(runtime.data_dir)
        slow.set()
        runtime.worker.thread.join(1)
        for _ in range(100):
            try:
                lock = DataDirectoryLock(runtime.data_dir)
                break
            except RuntimeError:
                time.sleep(0.01)
        else:
            self.fail("Data lock was not released after the outgoing request completed")
        lock.close()

    def test_stale_tickets_expire_without_exposing_server_cookie(self):
        access = DesktopAccess()
        access.origin = "http://127.0.0.1:1234"
        url = access.open_url()
        self.assertNotIn(access.cookie, url)
        token = url.split("ticket=", 1)[1]
        access._tickets[token] = 0
        self.assertFalse(access.consume(token))


if __name__ == "__main__":
    unittest.main()
