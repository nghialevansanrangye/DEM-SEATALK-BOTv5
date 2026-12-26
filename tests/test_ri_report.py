import base64
from contextlib import contextmanager
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from dem_bot import reconcile_bot, report_protocol, ri_report, seatalk
from dem_bot.commands import default_registry
from dem_bot.services import BotServices

NOW = 1794816982
URL = "https://wms.ssc.shopee.vn/rms_uss_downloads/api/v4/report?key=private"


def workbook():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(zipfile.ZipInfo("[Content_Types].xml"), "<Types/>")
        archive.writestr(zipfile.ZipInfo("xl/workbook.xml"), "<workbook/>")
    return stream.getvalue()


def task(number=2, site="VNDL", **values):
    return {
        "task_id": f"RC{number}",
        "ctime": NOW,
        "export_module": 11,
        "task_type": 201,
        "export_file_name": f"RC{number}_{site}_RI_ORDER_REPORT.xlsx",
        "task_status": 2,
        "processed_percentage": 100,
        "download_link": URL,
        **values,
    }


class FakeClock:
    def __init__(self):
        self.elapsed = 0

    def now(self):
        return NOW + self.elapsed

    def sleep(self, seconds):
        self.elapsed += seconds


class Transport:
    def __init__(self, lists, create=None, content=None):
        self.lists = iter(lists)
        self.calls = []
        self.create = create or {"retcode": 0, "data": {}}
        self.content = workbook() if content is None else content

    def ri_report(self, operation, **params):
        self.calls.append((operation, params))
        if operation == "list":
            rows = next(self.lists)
            data = rows if isinstance(rows, dict) else {"list": rows, "total": len(rows)}
            value = {"retcode": 0, "data": data}
        elif operation == "create":
            if isinstance(self.create, Exception):
                raise self.create
            value = self.create
        else:
            return {"status": 200, "body": base64.b64encode(self.content).decode()}
        return {"status": 200, "body": json.dumps(value)}


class RiReportTests(unittest.TestCase):
    def test_expired_export_journal_starts_fresh_without_touching_write_receipts(self):
        for phase in ("uncertain", "created", "invalid-task-id"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as folder:
                pending = Path(folder) / "pending.json"
                original = {
                    "site": "VNDL",
                    "start": NOW - report_protocol.DAYS_30 - 1,
                    "previous": ["RC1"],
                    "phase": phase,
                    "export_days": 7,
                }
                pending.write_text(json.dumps(original), encoding="utf-8")
                receipt = Path(folder) / "written-VNDL-preserved.json"
                receipt.write_text("uncertain Sheet write", encoding="utf-8")
                stock_receipt = Path(folder) / "ri-putaway.sqlite3"
                stock_receipt.write_bytes(b"preserved stock receipts")
                transport = Transport([[task(2)], [task(2), task(3)], [task(2), task(3)]])
                clock = FakeClock()
                result = ri_report.export_one(
                    transport,
                    "VNDL",
                    clock=clock.now,
                    monotonic=clock.now,
                    sleep=clock.sleep,
                    pending_path=pending,
                )
                self.assertEqual(result[0], task(3)["export_file_name"])
                self.assertEqual(
                    transport.calls[0], ("list", {"start": NOW - 7 * 86400, "end": NOW, "page": 1})
                )
                self.assertEqual([op for op, _ in transport.calls].count("create"), 1)
                archived = list(Path(folder).glob("pending-expired-*.json"))
                self.assertEqual(len(archived), 1)
                self.assertEqual(json.loads(archived[0].read_text()), original)
                self.assertEqual(receipt.read_text(), "uncertain Sheet write")
                self.assertEqual(stock_receipt.read_bytes(), b"preserved stock receipts")

    def test_expired_export_cannot_create_without_complete_fresh_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            pending = Path(folder) / "pending.json"
            pending.write_text(
                json.dumps(
                    {"site": "VNDL", "start": NOW - report_protocol.DAYS_30 - 1, "previous": []}
                ),
                encoding="utf-8",
            )
            transport = Transport([{"list": [], "total": 1}])
            clock = FakeClock()
            with self.assertRaises(ri_report.ReportError):
                ri_report.export_one(
                    transport,
                    "VNDL",
                    clock=clock.now,
                    monotonic=clock.now,
                    sleep=clock.sleep,
                    pending_path=pending,
                )
            self.assertEqual([op for op, _ in transport.calls], ["list"])

    def test_invalid_returned_task_id_never_falls_back_to_other_export(self):
        for returned_id in ("not-an-id", 12, "RC1"):
            with self.subTest(task_id=returned_id), tempfile.TemporaryDirectory() as folder:
                pending = Path(folder) / "pending.json"
                clock = FakeClock()
                transport = Transport(
                    [[task(1)], [task(2)], [task(2)]],
                    create={"retcode": 0, "data": {"task_id": returned_id}},
                )
                with self.assertRaisesRegex(ri_report.ReportError, "mã tác vụ"):
                    ri_report.export_one(
                        transport,
                        "VNDL",
                        clock=clock.now,
                        monotonic=clock.now,
                        sleep=clock.sleep,
                        pending_path=pending,
                    )
                self.assertEqual([op for op, _ in transport.calls], ["list", "create"])
                self.assertTrue(pending.exists())
                with self.assertRaisesRegex(ri_report.ReportError, "mã tác vụ"):
                    ri_report.export_one(
                        transport,
                        "VNDL",
                        clock=clock.now,
                        monotonic=clock.now,
                        sleep=clock.sleep,
                        pending_path=pending,
                    )
                self.assertEqual([op for op, _ in transport.calls], ["list", "create"])

    def test_report_error_exposes_operation_and_code_without_remote_message(self):
        transport = Mock()
        for operation, code in [("list", -224011), ("create", -12345)]:
            transport.ri_report.return_value = {
                "status": 200,
                "body": json.dumps(
                    {"retcode": code, "message": "private-cookie-and-url", "data": {}}
                ),
            }
            with (
                self.subTest(operation=operation),
                self.assertRaises(ri_report.ReportError) as caught,
            ):
                ri_report._call(transport, operation)
            self.assertIn(str(code), str(caught.exception))
            self.assertIn(
                "Report Center" if operation == "list" else "tạo báo cáo", str(caught.exception)
            )
            self.assertNotIn("private", str(caught.exception))
            if code == -224011:
                self.assertIn("Đăng nhập WMS", str(caught.exception))

    def test_failed_report_list_never_creates_an_export(self):
        transport = Mock()
        transport.ri_report.return_value = {
            "status": 200,
            "body": json.dumps({"retcode": -224011, "data": {}}),
        }
        with self.assertRaises(ri_report.ReportError):
            ri_report.export_one(transport, "VNDL")
        self.assertEqual([call.args[0] for call in transport.ri_report.call_args_list], ["list"])

    def test_scope_http_403_reports_login_failure_without_exporting(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(seatalk, "load_config", return_value={"enabled": True}),
            patch.object(
                ri_report.wms_sessions,
                "warehouse_scope",
                side_effect=ValueError(
                    "WMS từ chối HTTP 403. Đăng nhập hoặc chọn lại kho trong app."
                ),
            ),
            patch.object(ri_report, "export_one") as export,
            patch.object(ri_report.ri_sheet, "append_report") as write,
        ):
            result = ri_report.run(directory, "VNDB")
        self.assertFalse(result["ok"])
        self.assertIn("HTTP 403", result["message"])
        self.assertIn("Đăng nhập lại WMS", result["message"])
        self.assertNotIn("SeaTalk", result["message"])
        export.assert_not_called()
        write.assert_not_called()

    def test_unexpected_scope_error_shows_stage_without_private_details(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(seatalk, "load_config", return_value={"enabled": True}),
            patch.object(
                ri_report.wms_sessions,
                "warehouse_scope",
                side_effect=ValueError("secret-cookie-private-url"),
            ),
        ):
            result = ri_report.run(directory, "VNDB")
        self.assertIn("kết nối WMS/chọn kho", result["message"])
        self.assertNotIn("secret-cookie", result["message"])

    def test_date_selects_export_but_uses_default_sheet_filters(self):
        @contextmanager
        def scope(site):
            yield

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(ri_report.wms_sessions, "warehouse_scope", side_effect=scope),
            patch.object(ri_report.wms_sessions, "desktop_opener", return_value=Mock()),
            patch.object(
                ri_report, "export_one", return_value=("report.xlsx", workbook())
            ) as exporting,
            patch.object(seatalk, "load_config", return_value=None) as channel_config,
            patch.object(
                ri_report.ri_sheet,
                "append_report",
                return_value={"count": 0, "wms_qty": "0", "sku_count": 0},
            ) as writing,
        ):
            for site in ("VNDB", "VNDL"):
                result = ri_report.run(directory, site, done_date="23/11/2026")
                self.assertTrue(result["ok"])
                self.assertEqual(exporting.call_args.kwargs["export_date"], "23/11/2026")
                self.assertEqual(writing.call_args.kwargs, {})
                self.assertNotIn("Done Time", result["message"])
            channel_config.assert_not_called()

    def test_cleanup_failure_does_not_report_committed_sheet_as_failed(self):
        @contextmanager
        def scope(site):
            yield

        original_unlink = Path.unlink

        def fail_download_cleanup(path, *args, **kwargs):
            if path.suffix == ".xlsx":
                raise PermissionError("file still open")
            return original_unlink(path, *args, **kwargs)

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(ri_report.wms_sessions, "warehouse_scope", side_effect=scope),
            patch.object(ri_report.wms_sessions, "desktop_opener", return_value=Mock()),
            patch.object(ri_report, "export_one", return_value=("report.xlsx", workbook())),
            patch.object(seatalk, "load_config", return_value={"enabled": True}),
            patch.object(
                ri_report.ri_sheet,
                "append_report",
                return_value={"count": 1, "wms_qty": "2", "sku_count": 1},
            ),
            patch.object(Path, "unlink", fail_download_cleanup),
        ):
            result = ri_report.run(directory, "VNDB")
            self.assertTrue(result["ok"])
            self.assertEqual(result["data"]["reports"][0]["sheet"]["sku_count"], 1)

    def test_both_warehouses_recover_independently_from_competing_exports(self):
        with tempfile.TemporaryDirectory() as folder:
            for site in ("VNDB", "VNDL"):
                with self.subTest(site=site):
                    pending = Path(folder) / f"pending-{site}.json"
                    other = "VNDL" if site == "VNDB" else "VNDB"
                    other_pending = Path(folder) / f"pending-{other}.json"
                    other_pending.write_text("other warehouse state")
                    clock = FakeClock()
                    rows = [task(2, site), task(3, site), task(9, other)]
                    transport = Transport([[], rows])
                    with self.assertRaisesRegex(ri_report.ReportError, "nhiều tác vụ"):
                        ri_report.export_one(
                            transport,
                            site,
                            clock=clock.now,
                            monotonic=clock.now,
                            sleep=clock.sleep,
                            pending_path=pending,
                        )
                    self.assertFalse(pending.exists())
                    self.assertEqual(other_pending.read_text(), "other warehouse state")
                    self.assertNotIn("download", [op for op, _ in transport.calls])
                    ready = rows + [task(4, site)]
                    fresh = Transport([rows, ready, ready])
                    result = ri_report.export_one(
                        fresh,
                        site,
                        clock=clock.now,
                        monotonic=clock.now,
                        sleep=clock.sleep,
                        pending_path=pending,
                    )
                    self.assertEqual(result[0], task(4, site)["export_file_name"])
                    pending.unlink()
                    other_pending.unlink()

    def test_both_warehouses_use_returned_task_id_with_competing_exports(self):
        for site in ("VNDB", "VNDL"):
            with self.subTest(site=site):
                clock = FakeClock()
                rows = [task(2, site), task(3, site)]
                transport = Transport(
                    [[], rows, rows], create={"retcode": 0, "data": {"task_id": "RC2"}}
                )
                result = ri_report.export_one(
                    transport, site, clock=clock.now, monotonic=clock.now, sleep=clock.sleep
                )
                self.assertEqual(result[0], task(2, site)["export_file_name"])

    def test_create_task_id_disambiguates_and_is_saved_for_resume(self):
        with tempfile.TemporaryDirectory() as folder:
            pending = Path(folder) / "pending.json"
            clock = FakeClock()
            transport = Transport(
                [[], [task(), task(3)], [task(), task(3)]],
                create={"retcode": 0, "data": {"task_id": "RC2"}},
            )
            result = ri_report.export_one(
                transport,
                "VNDL",
                clock=clock.now,
                monotonic=clock.now,
                sleep=clock.sleep,
                pending_path=pending,
            )
            self.assertEqual(result[0], task()["export_file_name"])
            self.assertEqual(json.loads(pending.read_text())["task_id"], "RC2")
            resumed = Transport([[task(), task(3)], [task(), task(3)]])
            ri_report.export_one(
                resumed,
                "VNDL",
                clock=clock.now,
                monotonic=clock.now,
                sleep=clock.sleep,
                pending_path=pending,
            )
            self.assertNotIn("create", [op for op, _ in resumed.calls])

    def test_ambiguous_pending_is_archived_and_next_command_can_start_fresh(self):
        with tempfile.TemporaryDirectory() as folder:
            pending = Path(folder) / "pending.json"
            clock = FakeClock()
            transport = Transport([[], [task(), task(3)]])
            with self.assertRaisesRegex(ri_report.ReportError, "nhiều tác vụ"):
                ri_report.export_one(
                    transport,
                    "VNDL",
                    clock=clock.now,
                    monotonic=clock.now,
                    sleep=clock.sleep,
                    pending_path=pending,
                )
            self.assertFalse(pending.exists())
            self.assertEqual(len(list(Path(folder).glob("pending-ambiguous-*.json"))), 1)
            self.assertNotIn("download", [op for op, _ in transport.calls])
            fresh = Transport(
                [[task(), task(3)], [task(), task(3), task(4)], [task(), task(3), task(4)]]
            )
            result = ri_report.export_one(
                fresh,
                "VNDL",
                clock=clock.now,
                monotonic=clock.now,
                sleep=clock.sleep,
                pending_path=pending,
            )
            self.assertEqual(result[0], task(4)["export_file_name"])
            self.assertEqual([op for op, _ in fresh.calls].count("create"), 1)

    def test_new_task_with_server_clock_behind_is_downloaded(self):
        fresh = task(ctime=NOW - 2)
        transport = Transport([[], [fresh], [fresh]])
        self.assertEqual(self.export(transport)[0], fresh["export_file_name"])

    def test_pending_timeout_resumes_without_second_create(self):
        with tempfile.TemporaryDirectory() as folder:
            pending = Path(folder) / "pending.json"
            clock = FakeClock()
            first = Transport([[], []])
            with self.assertRaises(ri_report.ReportError):
                ri_report.export_one(
                    first,
                    "VNDL",
                    clock=clock.now,
                    monotonic=clock.now,
                    sleep=clock.sleep,
                    timeout=5,
                    pending_path=pending,
                )
            self.assertTrue(pending.exists())
            second = Transport([[task()], [task()]])
            result = ri_report.export_one(
                second,
                "VNDL",
                clock=clock.now,
                monotonic=clock.now,
                sleep=clock.sleep,
                timeout=20,
                pending_path=pending,
            )
            self.assertEqual(result[0], task()["export_file_name"])
            self.assertNotIn("create", [op for op, _ in second.calls])

    def export(self, transport, timeout=20):
        clock = FakeClock()
        return ri_report.export_one(
            transport,
            "VNDL",
            clock=clock.now,
            monotonic=clock.now,
            sleep=clock.sleep,
            timeout=timeout,
        )

    def test_old_files_wrong_site_and_type_are_not_sent(self):
        old = task(1)
        unrelated = [task(3, site="VNDB"), task(4, task_type=86)]
        ready = [old, task(), *unrelated]
        transport = Transport([[old], [old, task(task_status=1), *unrelated], ready, ready])
        name, content = self.export(transport)
        self.assertEqual(name, "RC2_VNDL_RI_ORDER_REPORT.xlsx")
        self.assertEqual(content, workbook())
        creates = [params for op, params in transport.calls if op == "create"]
        self.assertEqual(creates, [{"start": NOW - 30 * 86400, "end": NOW}])
        self.assertEqual(transport.calls[-1], ("download", {"url": URL}))

    def test_competing_task_on_second_poll_stops_download(self):
        transport = Transport([[], [task()], [task(), task(3)]])
        with self.assertRaisesRegex(ri_report.ReportError, "nhiều tác vụ"):
            self.export(transport)
        self.assertNotIn("download", [op for op, _ in transport.calls])

    def test_timeout_never_falls_back_to_old_file_or_repeats_create(self):
        transport = Transport([[task()], [task()], [task()]])
        with self.assertRaisesRegex(ri_report.ReportError, "thời gian"):
            self.export(transport, timeout=10)
        self.assertEqual([op for op, _ in transport.calls].count("create"), 1)
        self.assertNotIn("download", [op for op, _ in transport.calls])

    def test_create_network_failure_is_not_retried_and_does_not_leak(self):
        transport = Transport([[]], create=TimeoutError(URL))
        with self.assertRaises(ri_report.ReportError) as caught:
            self.export(transport)
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual([op for op, _ in transport.calls], ["list", "create"])

    def test_pagination_must_be_complete_before_creating(self):
        rows = [task(n) for n in range(100)]
        transport = Transport([{"list": rows, "total": 101}, {"list": [task(100)], "total": 101}])
        result = ri_report._tasks(transport, NOW - 600, NOW)
        self.assertEqual(len(result), 101)
        self.assertEqual([params["page"] for _, params in transport.calls], [1, 2])
        incomplete = Transport([{"list": [], "total": 1}])
        with self.assertRaises(ri_report.ReportError):
            self.export(incomplete)
        self.assertEqual(len(incomplete.calls), 1)

    def test_untrusted_download_and_html_response_are_rejected(self):
        for url in (
            "https://evil.example/a",
            URL.replace("/rms_uss_downloads/api/", "/api/delete/"),
        ):
            transport = Transport([[], [task(download_link=url)], [task(download_link=url)]])
            with self.assertRaises(ri_report.ReportError):
                self.export(transport)
            self.assertNotIn("download", [op for op, _ in transport.calls])
        transport = Transport([[], [task()], [task()]], content=b"<html>Login</html>")
        with self.assertRaisesRegex(ri_report.ReportError, "Excel"):
            self.export(transport)

    def test_transport_only_accepts_bounded_report_operations(self):
        args = {
            "operation": "create",
            "site": "VNDL",
            "identity": "a" * 64,
            "start": NOW - 2592000,
            "end": NOW,
        }
        self.assertEqual(report_protocol.validate_request(args), args)
        for changed in (
            {"url": URL},
            {"end": True},
            {"site": "OTHER"},
            {"start": NOW - 1},
            {"identity": ""},
            {"operation": "delete"},
        ):
            with self.assertRaises(ValueError):
                report_protocol.validate_request({**args, **changed})
        for url in (
            URL.replace("https:", "http:"),
            URL.replace("/api/", "/api/../"),
            URL.replace("/api/", "/api/%2e%2e/"),
            URL.replace("wms.ssc", "user@wms.ssc"),
        ):
            with self.assertRaises(ValueError):
                report_protocol.validate_download_url(url)

    def test_two_sites_scope_thread_and_partial_failure(self):
        active = []

        @contextmanager
        def scope(site):
            active.append(site)
            yield
            active.pop()

        def export(transport, site, **kwargs):
            self.assertEqual(active, [site])
            return f"RC2_{site}_RI_ORDER_REPORT.xlsx", workbook()

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(ri_report.wms_sessions, "warehouse_scope", side_effect=scope),
            patch.object(ri_report.wms_sessions, "desktop_opener", return_value=Mock()),
            patch.object(ri_report, "export_one", side_effect=export) as exporting,
            patch.object(seatalk, "load_config", return_value={"enabled": True}),
            patch.object(
                ri_report.ri_sheet,
                "append_report",
                side_effect=[
                    ri_report.RiFilterError("write failed"),
                    {
                        "count": 2,
                        "link": "https://docs.google.com/",
                        "wms_qty": "3",
                        "sku_count": 1,
                    },
                ],
            ) as writing,
            patch.object(seatalk, "send_file") as send,
        ):
            token = reconcile_bot.reply_destination.set(("group", "thread"))
            try:
                result = ri_report.run(directory, done_date="19/11/2026", return_3pl="GHN")
            finally:
                reconcile_bot.reply_destination.reset(token)
            self.assertFalse(result["ok"])
            self.assertEqual([c.args[1] for c in exporting.call_args_list], ["VNDL", "VNDB"])
            self.assertEqual(writing.call_count, 2)
            for call in writing.call_args_list:
                self.assertEqual(
                    call.kwargs,
                    {
                        "filters": {
                            "quality": "damage",
                            "box": "co",
                            "loc": "RS,TRONG",
                            "3pl": "GHN",
                        }
                    },
                )
            send.assert_not_called()
            self.assertEqual(len(list(Path(directory).rglob("*.xlsx"))), 1)
            self.assertTrue(Path(result["data"]["reports"][0]["file"]).exists())
            self.assertIsNone(result["data"]["reports"][1]["file"])
            self.assertTrue(result["data"]["reports"][1]["ok"])

    def test_command_service_and_busy_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            service = BotServices(Path(directory) / "bot.db", directory, "owner", 100, 1000)
            with patch.object(ri_report, "run", return_value={"ok": True}) as run:
                self.assertTrue(service.execute("xuất file VNDB")["ok"])
                run.assert_called_once_with(directory, "VNDB")
            with patch.object(ri_report, "run", return_value={"ok": True}) as run:
                self.assertTrue(service.execute("cập nhật sheet 20/11/2026")["ok"])
                run.assert_called_once_with(directory, None, done_date="20/11/2026")
            with patch.object(ri_report, "run", return_value={"ok": True}) as run:
                self.assertTrue(service.execute("cập nhật sheet 20/11/2026 GHN")["ok"])
                run.assert_called_once_with(
                    directory, None, done_date="20/11/2026", return_3pl="GHN"
                )
            with patch.object(ri_report, "run", return_value={"ok": True}) as run:
                self.assertTrue(service.execute("cập nhật sheet VNDB 3pl=SPX box=trống")["ok"])
                run.assert_called_once_with(
                    directory, "VNDB", filters={"3pl": "SPX", "box": "trong"}
                )
        for text in ("xuất file", "XUẤT DAME", "xuat ri", "xuất dem"):
            self.assertEqual(default_registry().parse(text).command_id, "report.export")
        with ri_report._RUN_LOCK, patch.object(seatalk, "load_config") as load:
            with self.assertRaisesRegex(ri_report.ReportError, "Đang có"):
                ri_report.run("unused")
            load.assert_not_called()


class SeaTalkFileTests(unittest.TestCase):
    def test_file_payload_for_group_thread_and_direct(self):
        for config in ({"mode": "group", "group_id": "group"}, {"employee_code": "person"}):
            client = seatalk.Client("app", "secret")
            thread = "thread" if config.get("mode") == "group" else None
            with patch.object(client, "_post", return_value={"code": 0}) as post:
                client.send_file(config, "report.xlsx", workbook(), thread_id=thread)
                message = post.call_args.args[1]["message"]
                self.assertEqual(message["tag"], "file")
                self.assertEqual(base64.b64decode(message["file"]["content"]), workbook())
                self.assertEqual(message.get("thread_id"), thread)
                self.assertTrue(post.call_args.kwargs["delivery"])

    def test_oversize_and_wrong_destination_never_send(self):
        client = seatalk.Client("app", "secret")
        with patch.object(client, "_post") as post:
            with self.assertRaises(seatalk.SeaTalkError):
                client.send_file({"employee_code": "person"}, "report.xlsx", b"x" * 3750001)
            post.assert_not_called()
        with (
            patch.object(
                seatalk, "load_config", return_value={"mode": "group", "group_id": "right"}
            ),
            patch.object(seatalk, "Client") as client,
        ):
            with self.assertRaises(seatalk.SeaTalkError):
                seatalk.send_file("unused", "report.xlsx", workbook(), group_id="wrong")
            client.assert_not_called()
