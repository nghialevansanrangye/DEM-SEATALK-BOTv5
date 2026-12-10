from contextlib import closing, contextmanager
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dem_bot import wms_sessions as bot_wms_sessions
from dem_tool.database import initialize_database
from dem_tool import wms_sessions as dem_tool_wms_sessions


class DemToolDatabaseTests(unittest.TestCase):
    def test_removed_ticket_feature_is_not_created_or_deleted_from_existing_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            database = data_dir / "dem.sqlite3"
            initialize_database(data_dir, database)
            with closing(sqlite3.connect(database)) as cx, cx:
                self.assertIsNone(
                    cx.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='work_tickets'"
                    ).fetchone()
                )
                cx.execute("CREATE TABLE work_tickets (id TEXT PRIMARY KEY)")
                cx.execute("INSERT INTO work_tickets VALUES ('existing')")

            initialize_database(data_dir, database)
            with closing(sqlite3.connect(database)) as cx:
                self.assertEqual(
                    cx.execute("SELECT id FROM work_tickets").fetchone(),
                    ("existing",),
                )


class DemToolWmsAdapterTests(unittest.TestCase):
    def test_shared_session_allows_inactive_warehouse_without_claiming_connected(self):
        states = {
            "VNDL": {"connected": True, "can_switch": True},
            "VNDB": {"connected": False, "can_switch": True},
        }
        with patch.object(bot_wms_sessions, "status", return_value=states):
            self.assertTrue(dem_tool_wms_sessions.available("VNDB"))
            self.assertFalse(dem_tool_wms_sessions.status(None)["VNDB"]["connected"])
            states["VNDB"]["can_switch"] = False
            self.assertFalse(dem_tool_wms_sessions.available("VNDB"))
            states["VNDB"]["connected"] = True
            self.assertTrue(dem_tool_wms_sessions.available("VNDB"))

    def setUp(self):
        self.controller = SimpleNamespace(runtime=SimpleNamespace(owner="local-bot"))
        dem_tool_wms_sessions.configure(self.controller)
        self.addCleanup(dem_tool_wms_sessions.configure, None)

    def test_dem_tool_holds_bot_warehouse_scope_for_the_complete_operation(self):
        calls = []

        @contextmanager
        def scope(site):
            self.assertEqual(bot_wms_sessions.request_owner.get(), "local-bot")
            calls.append(("enter", site))
            try:
                yield
            finally:
                calls.append(("exit", site))

        coordinator = SimpleNamespace(scope=scope)
        with patch.dict(bot_wms_sessions._WAREHOUSE_SESSIONS, {"local-bot": coordinator}):
            request_token = dem_tool_wms_sessions.request_owner.set("browser-workspace")
            try:
                with dem_tool_wms_sessions.warehouse_scope("VNDL"):
                    self.assertEqual(bot_wms_sessions.request_owner.get(), "local-bot")
                    self.assertEqual(dem_tool_wms_sessions.request_owner.get(), "browser-workspace")
            finally:
                dem_tool_wms_sessions.request_owner.reset(request_token)

        self.assertEqual(calls, [("enter", "VNDL"), ("exit", "VNDL")])
        self.assertIsNone(bot_wms_sessions.request_owner.get())

    def test_credentials_and_transport_are_scoped_to_the_bot_owner(self):
        transport = object()

        def credentials(site):
            self.assertEqual(site, "VNDB")
            self.assertEqual(bot_wms_sessions.request_owner.get(), "local-bot")
            return "__desktop_session__", "", ""

        def desktop_opener(site):
            self.assertEqual(site, "VNDB")
            self.assertEqual(bot_wms_sessions.request_owner.get(), "local-bot")
            return transport

        with (
            patch.object(bot_wms_sessions, "credentials", side_effect=credentials),
            patch.object(bot_wms_sessions, "desktop_opener", side_effect=desktop_opener),
        ):
            self.assertEqual(
                dem_tool_wms_sessions.credentials("VNDB"),
                ("__desktop_session__", "", ""),
            )
            self.assertIs(dem_tool_wms_sessions.desktop_opener("VNDB"), transport)
        self.assertIsNone(bot_wms_sessions.request_owner.get())
