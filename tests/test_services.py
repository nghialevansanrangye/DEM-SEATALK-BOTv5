from contextlib import closing
import gc
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from dem_bot import reconcile_bot, wms_sessions
from dem_bot.services import BotServices

LOC = "VNDB-DWH-01-01-11-01"


class ServiceTests(unittest.TestCase):
    def setUp(self):
        destination = reconcile_bot.reply_destination.set(('group', 'thread'))
        self.addCleanup(reconcile_bot.reply_destination.reset, destination)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(gc.collect)
        self.directory = Path(self.temp.name)
        self.db = self.directory / "bot.sqlite3"
        self.service = BotServices(self.db, self.directory, "local-bot", 50000, 1024 * 1024)
        self.config = {"enabled": True, "private_sheet": True, "sites": ["VNDB"]}
        self.settings = patch.object(reconcile_bot, "settings", return_value=self.config)
        self.settings.start()
        self.addCleanup(self.settings.stop)

    def test_local_commands_work_without_seatalk_or_enabled_bot(self):
        token = reconcile_bot.reply_destination.set(None)
        self.config['enabled'] = False
        try:
            with patch.object(reconcile_bot, 'run_for_chat', return_value={'ok': True, 'message': 'Local result'}) as run, \
                    patch.object(reconcile_bot, 'enqueue') as enqueue:
                for text, sites in [('đối chiếu VNDB', ('VNDB',)), ('check gap', ('VNDL', 'VNDB'))]:
                    result = self.service.execute(text)
                    self.assertTrue(result['ok'])
                    self.assertEqual(result['message'], 'Local result')
                    self.assertEqual(run.call_args.kwargs['sites'], sites)
                enqueue.assert_not_called()
        finally:
            reconcile_bot.reply_destination.reset(token)

    def test_unknown_command_has_no_job_or_network_side_effect(self):
        with (
            patch("dem_bot.services.wms_search.search") as search,
            patch.object(reconcile_bot, "enqueue") as enqueue,
        ):
            result = self.service.execute("đối chiếu VNDB; làm thêm việc khác")
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "unknown_command")
        search.assert_not_called()
        enqueue.assert_not_called()

    def test_manual_reconcile_is_immediate_and_uses_own_wms_context(self):
        observed = []

        def credentials(site):
            observed.append((site, wms_sessions.request_owner.get()))

        with (
            patch.object(wms_sessions, "credentials", side_effect=credentials),
            patch.object(reconcile_bot, "enqueue") as enqueue,
        ):
            result = self.service.execute("đối chiếu VNDB")
        self.assertTrue(result["ok"])
        self.assertEqual(observed, [("VNDB", "local-bot")])
        self.assertEqual(enqueue.call_args.args[1:], ("local-bot", "VNDB"))
        self.assertEqual(enqueue.call_args.kwargs, {"delay": 0})
        self.assertIsNone(wms_sessions.request_owner.get())
        self.assertIn("SeaTalk", result["message"])

    def test_disconnected_or_disabled_bot_never_accepts_manual_reconcile(self):
        with (
            patch.object(wms_sessions, "credentials", side_effect=ValueError("SECRET URL")),
            patch.object(reconcile_bot, "enqueue") as enqueue,
        ):
            result = self.service.execute("đối chiếu VNDB")
        self.assertFalse(result["ok"])
        self.assertNotIn("SECRET", json.dumps(result))
        enqueue.assert_not_called()
        self.assertIsNone(wms_sessions.request_owner.get())
        self.config["enabled"] = False
        with patch.object(reconcile_bot, "enqueue") as enqueue:
            result = self.service.execute("đối chiếu VNDB")
        self.assertEqual(result["code"], "bot_disabled")
        enqueue.assert_not_called()

    def test_combined_reconcile_queues_both_atomically_without_none_scope(self):
        with (
            patch.object(
                wms_sessions,
                "status",
                return_value={"VNDB": {"connected": True}, "VNDL": {"can_switch": True}},
            ),
            patch.object(wms_sessions, "warehouse_scope") as scope,
            patch("dem_bot.services.time.time", return_value=1234),
        ):
            result = self.service.execute("check gap")
        self.assertTrue(result["ok"])
        scope.assert_not_called()
        with closing(sqlite3.connect(self.db)) as cx, cx:
            jobs = cx.execute(
                "SELECT owner,site,due,state FROM reconcile_jobs ORDER BY site"
            ).fetchall()
        self.assertEqual(
            jobs,
            [
                ("local-bot", "VNDB", 1234, "pending"),
                ("local-bot", "VNDL", 1234, "pending"),
            ],
        )
        self.assertIsNone(wms_sessions.request_owner.get())
        self.assertIn("một báo cáo", result["message"])

    def test_combined_enqueue_failure_rolls_back_both_warehouses(self):
        original = reconcile_bot.enqueue

        def enqueue(cx, owner, site, **kwargs):
            if site == "VNDL":
                raise ValueError("second write failed")
            original(cx, owner, site, **kwargs)

        with (
            patch.object(wms_sessions, "status", return_value={"VNDB": {"can_switch": True}}),
            patch.object(reconcile_bot, "enqueue", side_effect=enqueue),
        ):
            result = self.service.execute("đối chiếu 2 kho")
        self.assertFalse(result["ok"])
        with closing(sqlite3.connect(self.db)) as cx, cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM reconcile_jobs").fetchone()[0], 0)
        self.assertIsNone(wms_sessions.request_owner.get())

    def test_combined_reconcile_requires_enabled_bot_and_shared_login(self):
        with (
            patch.object(
                wms_sessions,
                "status",
                return_value={"VNDB": {"connected": False}, "VNDL": {"connected": False}},
            ),
            patch.object(reconcile_bot, "enqueue") as enqueue,
        ):
            result = self.service.execute("check gap")
        self.assertEqual(result["code"], "wms_disconnected")
        enqueue.assert_not_called()
        self.config["enabled"] = False
        with patch.object(wms_sessions, "status") as status:
            result = self.service.execute("check gap")
        self.assertEqual(result["code"], "bot_disabled")
        status.assert_not_called()

    def test_location_is_fresh_exact_and_read_only(self):
        rows = [
            {"sku": "001", "location": LOC, "quantity": 2, "name": "Example"},
            {"sku": "002", "location": LOC, "quantity": 3},
            {"sku": "003", "location": LOC + "-EXTRA", "quantity": 99},
        ]
        with (
            patch.object(wms_sessions, "credentials"),
            patch("dem_bot.services.wms_search.search", return_value={"rows": rows}) as search,
            patch.object(reconcile_bot, "enqueue") as enqueue,
        ):
            result = self.service.execute("check loc " + LOC)
        self.assertTrue(result["ok"])
        self.assertEqual(search.call_args.args, ("VNDB", [LOC], 50000, 1024 * 1024))
        self.assertEqual(search.call_args.kwargs, {"force": True})
        self.assertEqual(result["data"]["count"], 2)
        self.assertEqual(result["data"]["total_quantity"], 5)
        self.assertFalse(result["data"]["truncated"])
        enqueue.assert_not_called()

    def test_large_location_caps_display_without_truncating_aggregate(self):
        rows = [{"sku": str(i), "location": LOC, "quantity": 1} for i in range(150)]
        with (
            patch.object(wms_sessions, "credentials"),
            patch("dem_bot.services.wms_search.search", return_value={"rows": rows}),
        ):
            result = self.service.execute("kiểm tra vị trí " + LOC)
        self.assertEqual(result["data"]["count"], 150)
        self.assertEqual(result["data"]["total_quantity"], 150)
        self.assertEqual(len(result["data"]["rows"]), 100)
        self.assertTrue(result["data"]["truncated"])

    def test_bad_or_incomplete_wms_response_does_not_mean_zero_stock(self):
        for payload in (
            {"rows": None},
            {"site": "VNDL", "rows": []},
            {"rows": [{"sku": "x", "location": LOC.replace("VNDB", "VNDL"), "quantity": 1}]},
            {"rows": [{"sku": "x", "location": LOC, "quantity": float("nan")}]},
            {"rows": [{"sku": "x", "location": LOC, "quantity": -1}]},
        ):
            with (
                self.subTest(payload=payload),
                patch.object(wms_sessions, "credentials"),
                patch("dem_bot.services.wms_search.search", return_value=payload),
            ):
                result = self.service.execute("check loc " + LOC)
            self.assertFalse(result["ok"])
            self.assertNotIn("data", result)

    def test_command_status_has_no_automatic_schedule(self):
        result = self.service.execute("trạng thái")
        self.assertTrue(result["ok"])
        self.assertNotIn("schedule", result["data"])
        trigger = result["data"]["trigger"]
        self.assertEqual(trigger["mode"], "command")
        self.assertEqual(trigger["command"], "check gap")
        self.assertEqual(trigger["sites"], ["VNDB"])
        self.assertTrue(trigger["enabled"])
        self.assertNotIn("19:00", result["message"])

    def test_help_is_usable_without_wms_and_status_database_is_isolated(self):
        with patch.object(wms_sessions, "credentials") as credentials:
            result = self.service.execute("help")
        self.assertTrue(result["ok"])
        commands = {item["id"] for item in result["data"]["commands"]}
        self.assertTrue({"help", "status", "email.prepare", "handover.compare"} <= commands)
        self.assertIn("report.export", {item["id"] for item in result["data"]["commands"]})
        credentials.assert_not_called()
        with closing(sqlite3.connect(self.db)) as cx, cx:
            tables = {row[0] for row in cx.execute("SELECT name FROM sqlite_master")}
        self.assertNotIn("sessions", tables)
        self.assertNotIn("monthly_ledger", tables)

    def test_email_commands_are_available_without_wms(self):
        prepared = {"ok": True, "command": "email.prepare", "message": "Prepared"}
        confirmed = {"ok": True, "command": "email.confirm", "message": "Sent"}
        with (
            patch("dem_bot.services.mail_report.prepare", return_value=prepared) as prepare,
            patch("dem_bot.services.mail_report.confirm", return_value=confirmed) as confirm,
            patch.object(wms_sessions, "credentials") as credentials,
        ):
            self.assertEqual(self.service.execute("tạo phiếu gửi mail"), prepared)
            self.assertEqual(self.service.execute("xác nhận gửi mail"), confirmed)
        prepare.assert_called_once_with(self.db, self.directory, "local-bot")
        confirm.assert_called_once_with(self.db, self.directory, "local-bot")
        credentials.assert_not_called()

    def test_reconcile_chat_returns_report_without_seatalk(self):
        with patch(
            "dem_bot.services.reconcile_bot.run_for_chat",
            return_value={"ok": True, "message": "Khớp: 2 SKU"},
        ) as run_chat:
            both = self.service.execute("xem đối chiếu")
            one = self.service.execute("xem đối chiếu VNDB")
        self.assertTrue(both["ok"])
        self.assertEqual(both["command"], "inventory.reconcile_chat")
        self.assertEqual(both["message"], "Khớp: 2 SKU")
        self.assertEqual(one["data"]["sites"], ["VNDB"])
        self.assertEqual(run_chat.call_args_list[0].kwargs["sites"], ("VNDL", "VNDB"))
        self.assertEqual(run_chat.call_args_list[1].kwargs["sites"], ("VNDB",))


if __name__ == "__main__":
    unittest.main()
