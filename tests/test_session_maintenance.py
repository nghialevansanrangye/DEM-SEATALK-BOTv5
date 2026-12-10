import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from dem_bot.desktop import DesktopController


class Transport:
    def __init__(self, site="VNDB"):
        self.lock = threading.RLock()
        self.site = site
        self._ready = True
        self._active_scopes = 0
        self.refresh_session = Mock(return_value=False)
        self.cookies = Mock(return_value=[])

    @property
    def ready(self):
        return self._ready


class SessionMaintenanceTests(unittest.TestCase):
    def controller(self):
        controller = DesktopController.__new__(DesktopController)
        controller.closed = False
        controller._connect_lock = threading.Lock()
        controller._session_notice_state = None
        controller.runtime = SimpleNamespace(data_dir="unused", owner="owner")
        controller._schedule_session_recovery = Mock(return_value=False)
        transport = Transport()
        transport.lock = threading.Lock()
        controller._transport = transport
        return controller, transport

    def test_probe_revalidates_auth_failures_without_unrequested_notification(self):
        for code, refreshed, expected in ((401, True, "healthy"), (401, False, "login_required")):
            controller, transport = self.controller()
            error = HTTPError("private-url", code, "secret", {}, None)
            transport.refresh_session.return_value = refreshed
            with (
                patch("dem_bot.desktop.wms_sessions.probe_desktop", side_effect=error),
                patch("dem_bot.desktop.seatalk.send_notification") as send,
                patch("dem_bot.desktop.wms_sessions.disconnect") as disconnect,
            ):
                self.assertEqual(controller._maintain_wms(), expected)
                transport.refresh_session.assert_called_once()
                send.assert_not_called()
                disconnect.assert_not_called()
                self.assertEqual(transport.ready, refreshed)
                self.assertFalse(controller._connect_lock.locked())
                self.assertFalse(transport.lock.locked())

    def test_healthy_and_network_failure_do_not_refresh_or_notify(self):
        for error in (
            None,
            TimeoutError("private"),
            HTTPError("private-url", 403, "Forbidden", {}, None),
        ):
            controller, transport = self.controller()
            with (
                patch("dem_bot.desktop.wms_sessions.probe_desktop", side_effect=error),
                patch("dem_bot.desktop.seatalk.send_notification") as send,
            ):
                self.assertEqual(
                    controller._maintain_wms(), "healthy" if error is None else "unavailable"
                )
                transport.refresh_session.assert_not_called()
                send.assert_not_called()

    def test_busy_read_is_not_interrupted(self):
        controller, transport = self.controller()
        with transport.lock:
            self.assertEqual(controller._maintain_wms(), "busy")
        transport.refresh_session.assert_not_called()

    def test_expired_warehouse_does_not_disconnect_healthy_warehouse(self):
        controller, parent = self.controller()
        children = {}
        for site in ("VNDB", "VNDL"):
            child = Transport(site)
            children[site] = child
        parent._site_transports = children
        expired = children["VNDB"]
        parent._verified_sites = set(children)
        parent.lock = threading.RLock()
        parent._ready = True
        children["VNDB"].refresh_session.return_value = False

        def probe(site, child):
            if site == "VNDB":
                raise HTTPError("private-url", 401, "expired", {}, None)

        with (
            patch("dem_bot.desktop.wms_sessions.probe_desktop", side_effect=probe),
            patch("dem_bot.desktop.wms_sessions.detach_desktop") as detach,
            patch("dem_bot.desktop.wms_sessions.disconnect") as disconnect,
            patch.object(controller, "_session_notice") as notice,
        ):
            self.assertEqual(controller._maintain_wms(), "login_required")
        self.assertEqual(set(parent._site_transports), {"VNDL", "VNDB"})
        self.assertTrue(parent._ready)
        self.assertFalse(expired._ready)
        detach.assert_called_once_with(expired)
        disconnect.assert_not_called()
        notice.assert_not_called()

    def test_auth_then_inconclusive_retry_preserves_existing_session(self):
        for second in (
            TimeoutError(),
            HTTPError("unused", 403, "", {}, None),
            HTTPError("unused", 503, "", {}, None),
        ):
            controller, transport = self.controller()
            with (
                self.subTest(second=type(second).__name__),
                patch(
                    "dem_bot.desktop.wms_sessions.probe_desktop",
                    side_effect=[HTTPError("unused", 401, "", {}, None), second],
                ),
                patch("dem_bot.desktop.wms_sessions.detach_desktop") as detach,
            ):
                self.assertEqual(controller._maintain_wms(), "unavailable")
                self.assertTrue(transport.ready)
                detach.assert_not_called()

    def test_typed_deferred_never_disconnects(self):
        class TypedTransport(Transport):
            def revalidate_session(self):
                return SimpleNamespace(status="deferred")

        controller, _ = self.controller()
        controller._transport = TypedTransport()
        with patch("dem_bot.desktop.wms_sessions.detach_desktop") as detach:
            self.assertEqual(controller._maintain_wms(), "deferred")
            self.assertTrue(controller._transport.ready)
            detach.assert_not_called()

    def test_expired_child_is_checked_again_and_restored_without_replaying_work(self):
        class TypedTransport(Transport):
            def revalidate_session(self):
                return SimpleNamespace(status="healthy")

        controller, parent = self.controller()
        child = TypedTransport()
        child._ready = parent._ready = False
        parent._site_transports = {"VNDB": child}
        with patch("dem_bot.desktop.wms_sessions.connect_desktop") as register:
            self.assertEqual(controller._maintain_wms(), "healthy")
            self.assertTrue(child.ready)
            self.assertTrue(parent.ready)
            register.assert_called_once()

    def test_notice_is_deduplicated_even_if_delivery_fails(self):
        controller, _ = self.controller()
        with patch("dem_bot.desktop.seatalk.send_notification", side_effect=RuntimeError()) as send:
            controller._session_notice("login_required")
            controller._session_notice("login_required")
            send.assert_called_once()
