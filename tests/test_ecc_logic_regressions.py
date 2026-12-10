"""Offline regressions for session lifecycle and report selection edge cases."""

from contextlib import ExitStack
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
import zipfile

from dem_bot import onhand_report as oh, reconcile_bot, ri_location, spreadsheet_io, wms_sessions
from dem_bot.desktop import DesktopController
from dem_bot.direct_wms import DirectWms
from dem_bot.ri_filter import RiFilterError
from dem_bot.wms_manual import parse_session
from dem_bot.sheet_source import SheetSnapshot, SheetTab
from tests.test_onhand_report import file_content
from tests.test_sheet_source import workbook
from tests.test_wms_manual import COOKIE


class EccLogicTests(unittest.TestCase):
    def connection(self):
        connection = DirectWms("ecc-regression", lambda: parse_session(COOKIE))
        self.addCleanup(connection.close)
        with patch.object(wms_sessions, "probe_desktop"):
            connection.connect()
        return connection

    def test_logout_does_not_clear_session_while_child_operation_is_active(self):
        controller = DesktopController.__new__(DesktopController)
        controller._connect_lock = threading.Lock()
        controller._browser_login_lock = threading.RLock()
        controller._browser_login_thread = None
        controller._login_generation = 0
        controller._browser_login_stop = None
        controller._transport = Mock(lock=threading.RLock(), _active_scopes=1)
        controller._session_store = Mock()
        controller.runtime = Mock(data_dir="unused")
        controller._disconnect_transport = Mock()
        with patch("dem_bot.wms_profile.clear_profile") as revoke:
            result = controller.logout_wms()
            revoke.assert_called_once_with("unused")
        self.assertFalse(result["ok"])
        controller._session_store.clear.assert_not_called()
        controller._disconnect_transport.assert_not_called()

    def test_refresh_targets_requested_warehouse_not_imported_warehouse(self):
        connection = self.connection()
        self.assertEqual(connection.site, "VNDB")
        wms_sessions.register_warehouse_session(connection.owner, connection)
        token = wms_sessions.request_owner.set(connection.owner)
        try:
            with patch.object(wms_sessions, "probe_desktop_identity") as probe:
                self.assertTrue(wms_sessions.try_refresh("VNDL"))
                probe.assert_called_once_with("VNDL", connection._site_transports["VNDL"])
                self.assertFalse(wms_sessions.try_refresh("VNDL"))
        finally:
            wms_sessions.request_owner.reset(token)

    def test_close_waits_for_checkpoint_and_prevents_later_saves(self):
        connection = self.connection()
        saving, release, closed = threading.Event(), threading.Event(), threading.Event()

        def remember(state):
            saving.set()
            if not release.wait(3):
                raise AssertionError("checkpoint test timed out")

        connection.remember = Mock(side_effect=remember)
        saver = threading.Thread(target=connection.checkpoint, daemon=True)

        def close():
            connection.close()
            closed.set()

        closer = threading.Thread(target=close, daemon=True)
        saver.start()
        self.assertTrue(saving.wait(2))
        closer.start()
        try:
            self.assertFalse(closed.wait(0.05))
        finally:
            release.set()
            saver.join(3)
            closer.join(3)
        self.assertTrue(closed.is_set())
        connection.checkpoint()
        connection.remember.assert_called_once()

    @staticmethod
    def task(number):
        return dict(
            task_id=f"RC{number}",
            export_module=3,
            task_type=86,
            export_file_name=f"RC{number}_VNDL_ON-HAND_INVENTORY_MAP.xlsx",
            task_status=2,
            processed_percentage=100,
            download_link=f"file-{number}",
        )

    def test_create_task_id_disambiguates_competing_onhand_exports(self):
        transport = Mock(site="VNDL")
        transport.create_onhand_export.return_value = {"retcode": 0, "data": {"task_id": "RC2"}}
        transport.onhand_report.return_value = file_content()
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(oh, "tasks", side_effect=[{}, {"RC1": self.task(1), "RC2": self.task(2)}]),
        ):
            self.assertEqual(len(oh.fetch(folder, "VNDL", 12, {"DBC"}, 50, transport=transport)), 2)
        transport.onhand_report.assert_called_once_with("download", url="file-2")

    def test_pinned_pending_task_ignores_new_competing_exports(self):
        transport = Mock(site="VNDL")
        transport.onhand_report.return_value = file_content()
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "gap-onhand"
            directory.mkdir()
            (directory / "pending-VNDL.json").write_text(
                json.dumps(
                    dict(site="VNDL", month=12, start=0, created=100, previous=[], task_id="RC2")
                )
            )
            with patch.object(oh, "tasks", return_value={"RC1": self.task(1), "RC2": self.task(2)}):
                oh.fetch(folder, "VNDL", 12, {"DBC"}, 50, transport=transport, clock=lambda: 101)
        transport.create_onhand_export.assert_not_called()
        transport.onhand_report.assert_called_once_with("download", url="file-2")

    def test_old_or_previous_month_pending_does_not_permanently_block_gap(self):
        for month, created in ((11, 4999), (12, 100)):
            with (
                self.subTest(month=month, created=created),
                tempfile.TemporaryDirectory() as folder,
            ):
                directory = Path(folder) / "gap-onhand"
                directory.mkdir()
                pending = directory / "pending-VNDL.json"
                pending.write_text(
                    json.dumps(
                        dict(
                            site="VNDL",
                            month=month,
                            created=created,
                            start=0,
                            previous=[],
                            task_id="RC1",
                        )
                    )
                )
                transport = Mock(site="VNDL")
                transport.create_onhand_export.return_value = {"retcode": 0, "data": {}}
                transport.onhand_report.return_value = file_content()
                with patch.object(
                    oh,
                    "tasks",
                    side_effect=[
                        {"RC1": self.task(1)},
                        {"RC1": self.task(1), "RC2": self.task(2)},
                        {"RC1": self.task(1), "RC2": self.task(2)},
                    ],
                ):
                    oh.fetch(
                        folder,
                        "VNDL",
                        12,
                        {"DBC"},
                        50,
                        transport=transport,
                        clock=lambda: 5000,
                        sleep=lambda _: None,
                    )
                transport.onhand_report.assert_called_once_with("download", url="file-2")
                self.assertEqual(len(list(directory.glob("expired-*.json"))), 1)

    def test_invalid_pending_is_preserved_without_new_export(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "gap-onhand"
            directory.mkdir()
            pending = directory / "pending-VNDL.json"
            pending.write_text("[]")
            transport = Mock(site="VNDL")
            with self.assertRaises(oh.OnhandError):
                oh.fetch(folder, "VNDL", 12, {"DBC"}, 50, transport=transport)
            transport.create_onhand_export.assert_not_called()
            self.assertEqual(pending.read_text(), "[]")

    def test_excel_bad_string_reference_is_rejected_instead_of_wrong_sku(self):
        for index in ("-1", "99", "bad"):
            with self.subTest(index=index), ExitStack() as stack:
                original = stack.enter_context(
                    zipfile.ZipFile(io.BytesIO(workbook([("Sheet", [["SKU"]])])))
                )
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w") as archive:
                    for name in original.namelist():
                        content = original.read(name)
                        if name == "xl/worksheets/sheet1.xml":
                            content = (
                                '<worksheet xmlns="' + spreadsheet_io.M[1:-1] + '"><sheetData>'
                                '<row><c r="A1" t="s"><v>' + index + "</v></c></row>"
                                "</sheetData></worksheet>"
                            ).encode()
                        archive.writestr(name, content)
                    archive.writestr(
                        "xl/sharedStrings.xml",
                        '<sst xmlns="'
                        + spreadsheet_io.M[1:-1]
                        + '"><si><t>WRONG-SKU</t></si></sst>',
                    )
                with self.assertRaises(ValueError):
                    spreadsheet_io.read_xlsx(buffer.getvalue())

    def test_oversized_workbook_is_rejected_before_metadata_decompression(self):
        archive = Mock()
        archive.infolist.return_value = [Mock(file_size=251 * 1024 * 1024)]
        with self.assertRaises(ValueError):
            spreadsheet_io.xlsx_sheet_names(archive)
        archive.read.assert_not_called()

    def test_cell_month_cannot_disguise_old_location(self):
        cells = [["VNDL-DBC-01-01-11-01", ">=70% Damage", "", "12"]]
        with self.assertRaises(RiFilterError):
            ri_location.resolve_location(cells, "VNDL", "SPX", "", "100%", 12)

    def test_onhand_auth_retry_restarts_sheet_read_but_forbidden_is_not_retried(self):
        for status in (401, 403):
            with (
                self.subTest(status=status),
                tempfile.TemporaryDirectory() as folder,
                ExitStack() as stack,
            ):
                worker = reconcile_bot.Worker(Path(folder) / "bot.sqlite3", folder, 1000, 100000)
                stack.enter_context(patch.object(worker, "_batch_current", return_value=True))
                stack.enter_context(patch.object(wms_sessions, "warehouse_scope"))
                stack.enter_context(patch.object(wms_sessions, "credentials"))
                refresh = stack.enter_context(
                    patch.object(wms_sessions, "try_refresh", return_value=True)
                )
                sheet = SheetSnapshot(
                    (
                        SheetTab(
                            "VNDL",
                            [
                                ["Sku", "Location_id", "WMS Qty"],
                                ["123", "VNDL-DBC-01-01-12-01", "2"],
                            ],
                        ),
                    )
                )
                reads = stack.enter_context(
                    patch.object(reconcile_bot, "read_sheets", return_value=sheet)
                )
                error = HTTPError("https://example.invalid", status, "test", {}, None)
                self.addCleanup(error.close)
                fetch = stack.enter_context(
                    patch.object(
                        oh,
                        "fetch",
                        side_effect=[
                            error,
                            [{"sku": "123", "location": "VNDL-DBC-01-01-12-01", "quantity": 2}],
                        ],
                    )
                )
                outcome = worker._read_site("ecc", "VNDL", [], {}, 12)
                if status == 401:
                    self.assertEqual(outcome["state"], "sent")
                    refresh.assert_called_once_with("VNDL")
                    self.assertEqual(reads.call_count, 3)
                    self.assertEqual(fetch.call_count, 2)
                else:
                    self.assertEqual(outcome["state"], "error")
                    refresh.assert_not_called()
                    self.assertEqual(fetch.call_count, 1)
