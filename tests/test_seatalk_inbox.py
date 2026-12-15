import copy
import gc
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from dem_bot import mail_report, reconcile_bot as bot
from dem_bot.seatalk_inbox import CommandInbox, GROUP_EVENT, DIRECT_EVENT
from dem_bot import seatalk_receiver, wms_sessions
from dem_bot.sheet_source import SheetSnapshot, SheetTab


class InboxTests(unittest.TestCase):
    def test_local_chat_followup_and_confirmation_stay_in_thread(self):
        from dem_bot import ai_settings

        ai_settings.save(self.root, {"enabled": True, "model": "local"})
        self.inbox.conversation.complete = unittest.mock.Mock(side_effect=[
            {"command": "", "question": "Bạn cần kho nào, ngày nào?"},
            {"command": "sheet VNDL 12/12/2026", "question": ""},
        ])
        service = unittest.mock.Mock()
        service.execute.return_value = {"ok": False, "message": "test service only"}
        first = self.event("Mình cần cập nhật bảng tính")
        with patch("dem_bot.seatalk.send_notification", return_value=True):
            self.assertEqual(self.inbox.handle_event(first), "queued")
            self.inbox.process_next(service)
            second = self.event("Kho L ngày 12/12/2026 nhé")
            second["event_id"] = "event-2"
            second["event_type"] = "new_message_received_from_thread"
            second["event"]["message"].update(message_id="message-2", thread_id="message-1")
            self.assertEqual(self.inbox.handle_event(second), "queued")
            self.inbox.process_next(service)
            service.execute.assert_not_called()
            reply = copy.deepcopy(second)
            reply["event_id"] = "event-3"
            reply["event"]["message"]["message_id"] = "message-3"
            reply["event"]["message"]["text"]["plain_text"] = "đúng"
            self.assertEqual(self.inbox.handle_event(reply), "queued")
            self.inbox.process_next(service)
        service.execute.assert_called_once_with("sheet VNDL 12/12/2026")
        history = self.inbox.conversation.complete.call_args.args[1]
        self.assertTrue(any(m["content"] == "Mình cần cập nhật bảng tính" for m in history))

    def test_local_ai_still_blocks_unmapped_shared_actor_and_group_chatter(self):
        from dem_bot import ai_settings

        ai_settings.save(self.root, {"enabled": True, "model": "local"})
        self.inbox.owner_resolver = lambda _actor: None
        self.inbox.conversation.complete = unittest.mock.Mock()
        service = unittest.mock.Mock()
        event = self.event("Xin chào")
        chatter = copy.deepcopy(event)
        chatter["event_type"] = "new_message_received_from_group_chat"
        self.assertEqual(self.inbox.handle_event(chatter), "ignored")
        self.assertEqual(self.inbox.handle_event(event), "queued")
        with patch("dem_bot.seatalk.send_notification", return_value=True):
            self.inbox.process_next(service)
        self.inbox.conversation.complete.assert_not_called()
        service.execute.assert_not_called()

    def test_natural_group_request_uses_same_command_service(self):
        event = self.event("@Check gap dem gửi mail SPX 09/12/2026")
        self.assertEqual(self.inbox.handle_event(event), "queued")
        service = unittest.mock.Mock()
        service.execute.return_value = {"ok": False, "message": "prepared only"}
        with patch("dem_bot.seatalk.send_notification", return_value=True):
            self.assertTrue(self.inbox.process_next(service))
        service.execute.assert_called_once_with("doi soat spx 09/12/2026")

    def test_unmapped_shared_user_cannot_reach_ai_interpreter(self):
        self.assertEqual(self.inbox.handle_event(self.event("@Check gap dem tìm báo cáo SPX")), "queued")
        self.inbox.owner_resolver = lambda _actor: None
        service = unittest.mock.Mock()
        with (
            patch("dem_bot.command_ai.interpret") as interpreter,
            patch("dem_bot.seatalk.send_notification", return_value=True) as notify,
        ):
            self.assertTrue(self.inbox.process_next(service))
        interpreter.assert_not_called()
        service.execute.assert_not_called()
        self.assertIn("quyền thao tác", notify.call_args.args[2])

    def test_shared_privacy_mode_returns_safe_clarification(self):
        self.inbox.privacy_url = "https://internal.example/dashboard"
        self.assertEqual(self.inbox.handle_event(self.event("@DEM Bot gửi báo cáo")), "queued")
        service = unittest.mock.Mock()
        with patch("dem_bot.seatalk.send_notification", return_value=True) as notify:
            self.assertTrue(self.inbox.process_next(service))
        service.execute.assert_not_called()
        self.assertIn("WH hay đối soát SPX", notify.call_args.args[2])

    def test_ai_sheet_proposal_requires_same_actor_and_thread_confirmation(self):
        request = self.event("@DEM Bot lấy sheet kho L ngày 10/12/2026 nhé")
        self.assertEqual(self.inbox.handle_event(request), "queued")
        service = unittest.mock.Mock()
        service.execute.return_value = {"ok": False, "message": "service reached"}
        interpretation = {"command": "sheet VNDL 10/12/2026", "question": ""}
        with (
            patch("dem_bot.command_ai.interpret", return_value=interpretation),
            patch("dem_bot.seatalk.send_notification", return_value=True) as notify,
        ):
            self.assertTrue(self.inbox.process_next(service))
        service.execute.assert_not_called()
        self.assertIn("Trả lời 'đúng'", notify.call_args.args[2])

        reply = self.event("đúng")
        reply["event_id"] = "event-2"
        reply["event_type"] = "new_message_received_from_thread"
        reply["event"]["message"]["message_id"] = "message-2"
        reply["event"]["message"]["thread_id"] = "message-1"
        foreign = copy.deepcopy(reply)
        foreign["event"]["message"]["sender"]["employee_code"] = "employee-2"
        self.assertEqual(self.inbox.handle_event(foreign), "ignored")
        stopped = copy.deepcopy(reply)
        stopped["event"]["message"]["text"]["plain_text"] = "dừng"
        self.assertEqual(self.inbox.handle_event(stopped), "ignored")
        self.assertEqual(self.inbox.handle_event(reply), "queued")
        with patch("dem_bot.seatalk.send_notification", return_value=True):
            self.assertTrue(self.inbox.process_next(service))
        service.execute.assert_called_once_with("sheet VNDL 10/12/2026")
        self.assertEqual(self.inbox.handle_event(copy.deepcopy(reply)), "duplicate")

    def test_check_gap_ack_once_after_enqueue_in_original_thread(self):
        event = self.event("check gap")
        with patch("dem_bot.seatalk.send_notification", return_value=True) as send:
            self.assertEqual(self.inbox.handle_event(event), "queued")
            self.assertEqual(self.inbox.handle_event(event), "duplicate")
        send.assert_called_once()
        self.assertIn("Đang xử lý lệnh: check gap", send.call_args.args[2])
        self.assertEqual(
            send.call_args.kwargs, {"group_id": "opaque-group==", "thread_id": "message-1"}
        )
        self.assertEqual(len(bot.status(self.db, "local-bot")), 2)

    def test_spx_creator_using_wh_confirmation_gets_correct_instruction(self):
        from unittest.mock import Mock
        from dem_bot import handover_mail

        pending = handover_mail.pending_path(self.root, "local-bot")
        pending.parent.mkdir()
        pending.write_text(
            json.dumps(
                {
                    "authorized_actor": hashlib.sha256(b"group:employee-1").hexdigest(),
                }
            ),
            encoding="utf-8",
        )
        self.assertEqual(self.inbox.handle_event(self.event("xác nhận gửi mail")), "queued")
        services = Mock()
        with patch("dem_bot.seatalk.send_notification", return_value=True) as send:
            self.assertTrue(self.inbox.process_next(services))
        services.execute.assert_not_called()
        self.assertIn("Bạn là người tạo phiếu SPX", send.call_args.args[2])
        self.assertIn("xác nhận gửi mail SPX", send.call_args.args[2])

    def test_restart_commits_only_after_successful_reply(self):
        from unittest.mock import Mock

        self.assertEqual(self.inbox.handle_event(self.event("cập nhật bot")), "queued")
        calls = []
        with (
            patch(
                "dem_bot.seatalk_inbox.restart.prepare",
                return_value={"ok": True, "message": "Restart"},
            ),
            patch(
                "dem_bot.seatalk_inbox.seatalk.send_notification",
                side_effect=lambda *a, **k: calls.append("reply") or True,
            ),
            patch(
                "dem_bot.seatalk_inbox.restart.commit", side_effect=lambda: calls.append("restart")
            ),
        ):
            self.assertTrue(self.inbox.process_next(Mock()))
        # First "reply" = ack tức thì ("Đang xử lý..."), second = kết quả thực,
        # then restart.commit() is called.
        self.assertEqual(calls, ["reply", "reply", "restart"])
        self.assertTrue(self.inbox.stop_event.is_set())

    def test_restart_does_not_stop_bot_when_reply_fails(self):
        from unittest.mock import Mock

        self.assertEqual(self.inbox.handle_event(self.event("khởi động lại bot")), "queued")
        with (
            patch("dem_bot.seatalk_inbox.restart.prepare", return_value={"ok": True}),
            patch("dem_bot.seatalk_inbox.seatalk.send_notification", return_value=False),
            patch("dem_bot.seatalk_inbox.restart.commit") as commit,
        ):
            self.inbox.process_next(Mock())
        commit.assert_not_called()
        self.assertFalse(self.inbox.stop_event.is_set())

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(gc.collect)
        self.root = Path(directory.name)
        self.db = self.root / "bot.sqlite3"
        (self.root / "bot.json").write_text(
            json.dumps({"enabled": True, "sites": ["VNDB", "VNDL"]})
        )
        self.destination = {
            "enabled": True,
            "app_id": "app-test",
            "mode": "group",
            "group_id": "opaque-group==",
        }
        self.config()
        self.inbox = CommandInbox(self.db, self.root, "local-bot")

    def config(self):
        (self.root / "seatalk.json").write_text(json.dumps(self.destination))

    def event(self, text="check gap"):
        return {
            "event_id": "event-1",
            "event_type": GROUP_EVENT,
            "event": {
                "group_id": "opaque-group==",
                "message": {
                    "message_id": "message-1",
                    "tag": "text",
                    "sender": {"employee_code": "employee-1", "sender_type": 1},
                    "text": {"plain_text": text},
                },
            },
        }

    def test_authorized_group_queues_both_atomically_and_only_once(self):
        event = self.event("@Kiểm tra DEM CHECK GAP")
        self.assertEqual(self.inbox.handle_event(event), "queued")
        self.assertEqual(self.inbox.handle_event(event), "duplicate")
        restarted = CommandInbox(self.db, self.root, "local-bot")
        self.assertEqual(restarted.handle_event(event), "duplicate")
        jobs = bot.status(self.db, "local-bot")
        self.assertEqual({job["site"] for job in jobs}, {"VNDB", "VNDL"})
        self.assertEqual(len({job["due"] for job in jobs}), 1)
        with closing(sqlite3.connect(self.db)) as cx, cx:
            self.assertEqual(
                cx.execute("SELECT sum(generation) FROM reconcile_jobs").fetchone()[0], 2
            )
            self.assertEqual(cx.execute("SELECT count(*) FROM seatalk_requests").fetchone()[0], 1)
            self.assertEqual(
                {row[0] for row in cx.execute("SELECT origin FROM reconcile_jobs")}, {"seatalk"}
            )

    def test_same_message_different_callback_event_cannot_duplicate_work(self):
        first = self.event()
        second = copy.deepcopy(first)
        second["event_id"] = "event-2"
        self.assertEqual(self.inbox.handle_event(first), "queued")
        self.assertEqual(self.inbox.handle_event(second), "duplicate")

    def test_report_export_event_is_durable_deduplicated_and_keeps_thread(self):
        event = self.event("xuất file")
        event["event"]["message"]["thread_id"] = "report-thread"
        self.assertEqual(self.inbox.handle_event(event), "queued")
        self.assertEqual(self.inbox.handle_event(event), "duplicate")
        from contextlib import closing

        with closing(sqlite3.connect(self.db)) as cx:
            rows = cx.execute(
                "SELECT command_text,reply_group_id,reply_thread_id FROM seatalk_command_jobs"
            ).fetchall()
        self.assertEqual(rows, [("xuất file", "opaque-group==", "report-thread")])

    def test_sdk_regular_group_and_mention_events_share_one_message_identity(self):
        regular = self.event()
        regular["event_type"] = "new_message_received_from_group_chat"
        regular["event"]["message"]["sender"] = {"seatalk_id": "1239487273", "sender_type": 1}
        mentioned = copy.deepcopy(regular)
        mentioned["event_type"] = GROUP_EVENT
        mentioned["event_id"] = "separate-mention-event"
        self.assertEqual(self.inbox.handle_event(regular), "queued")
        self.assertEqual(self.inbox.handle_event(mentioned), "duplicate")

    def test_sdk_thread_message_still_requires_configured_group(self):
        event = self.event()
        event["event_type"] = "new_message_received_from_thread"
        event["event"]["message"]["thread_id"] = "thread-1"
        event["event"]["group_id"] = "other-group"
        self.assertEqual(self.inbox.handle_event(event), "ignored")
        event["event"]["group_id"] = self.destination["group_id"]
        self.assertEqual(self.inbox.handle_event(event), "queued")

    def test_concurrent_redelivery_commits_one_request(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            result = list(pool.map(self.inbox.handle_event, [self.event()] * 4))
        self.assertEqual(result.count("queued"), 1)
        self.assertEqual(result.count("duplicate"), 3)

    def test_queue_failure_rolls_back_dedup_and_both_jobs(self):
        original = bot.enqueue

        def enqueue(cx, owner, site, **kwargs):
            if site == "VNDL":
                raise RuntimeError("injected failure")
            return original(cx, owner, site, **kwargs)

        with patch.object(bot, "enqueue", side_effect=enqueue):
            with self.assertRaises(RuntimeError):
                self.inbox.handle_event(self.event())
        self.assertEqual(bot.status(self.db, "local-bot"), [])
        self.assertEqual(self.inbox.handle_event(self.event()), "queued")

    def test_other_group_bot_sender_unknown_command_or_app_never_queue(self):
        mutations = []
        event = self.event()
        event["event"]["group_id"] = "other-group"
        mutations.append(event)
        event = self.event()
        event["event"]["message"]["sender"]["sender_type"] = 2
        mutations.append(event)
        event = self.event()
        event["app_id"] = "other-app"
        mutations.append(event)
        mutations += [
            self.event("please check gap now"),
            self.event("check gap; delete data"),
            self.event("gửi email người khác"),
        ]
        for event in mutations:
            self.assertEqual(self.inbox.handle_event(event), "ignored")
        self.assertEqual(bot.status(self.db, "local-bot"), [])

    def test_private_commands_only_accept_configured_employee(self):
        self.destination = {
            "enabled": True,
            "mode": "single",
            "app_id": "app-test",
            "employee_code": "owner",
        }
        self.config()
        event = self.event()
        event["event_type"] = DIRECT_EVENT
        event["event"] = {"employee_code": "other", "message": event["event"]["message"]}
        self.assertEqual(self.inbox.handle_event(event), "ignored")
        event["event"]["employee_code"] = "owner"
        self.assertEqual(self.inbox.handle_event(event), "queued")

    def test_group_chat_templates_queue_and_deduplicate_for_command_worker(self):
        commands = (
            "@DEM Bot check gap",
            "@DEM Bot đối chiếu VNDB",
            "đối chiếu VNDL",
            "check loc VNDB-DWH-01-01-11-01",
            "trạng thái",
            "trợ giúp",
            "tạo phiếu gửi mail",
            "xác nhận gửi mail",
        )
        for index, command in enumerate(commands, 1):
            with self.subTest(command=command):
                event = self.event(command)
                event["event_id"] = f"event-{index}"
                event["event"]["message"]["message_id"] = f"message-{index}"
                self.assertEqual(self.inbox.handle_event(event), "queued")
                if command == "@DEM Bot check gap":
                    continue
                self.assertEqual(self.inbox.handle_event(event), "duplicate")
        with closing(sqlite3.connect(self.db)) as cx, cx:
            queued = cx.execute(
                "SELECT command_text FROM seatalk_command_jobs ORDER BY received_at"
            ).fetchall()
        self.assertEqual(
            {row[0] for row in queued},
            {
                "đối chiếu VNDB",
                "đối chiếu VNDL",
                "check loc VNDB-DWH-01-01-11-01",
                "trạng thái",
                "trợ giúp",
                "tạo phiếu gửi mail",
                "xác nhận gửi mail",
            },
        )
        self.assertEqual(
            {job["site"] for job in bot.status(self.db, "local-bot")},
            {"VNDB", "VNDL"},
        )

    def test_command_worker_runs_queued_command_and_sends_reply(self):
        event = self.event("trạng thái")
        self.assertEqual(self.inbox.handle_event(event), "queued")
        result = {
            "ok": True,
            "message": "Trạng thái hiện tại.",
            "data": {
                "trigger": {"enabled": True, "command": "check gap"},
                "wms": {"VNDL": {"connected": True}, "VNDB": {"connected": False}},
            },
        }

        class Services:
            def execute(self, command):
                self.command = command
                return result

        services = Services()
        with patch("dem_bot.seatalk.send_notification", return_value=True) as send:
            self.assertTrue(self.inbox.process_next(services))
        self.assertEqual(services.command, "trạng thái")
        self.assertEqual(send.call_args.args[1], "DEM Bot")
        self.assertIn("VNDL: đã kết nối", send.call_args.args[2])
        self.assertIn("VNDB: chưa xác nhận phiên", send.call_args.args[2])
        with closing(sqlite3.connect(self.db)) as cx, cx:
            state = cx.execute("SELECT state FROM seatalk_command_jobs").fetchone()[0]
        self.assertEqual(state, "sent")

    def test_single_warehouse_ack_and_delayed_report_keep_original_thread(self):
        from contextlib import closing
        from dem_bot.services import BotServices

        services = BotServices(self.db, self.root, "local-bot", 50000, 20000000)
        for index, site in enumerate(("VNDL", "VNDB")):
            event = self.event("check " + site.lower())
            event["event_id"] = f"event-{index}"
            event["event"]["message"]["message_id"] = f"message-{index}"
            self.assertEqual(self.inbox.handle_event(event), "queued")
            with (
                patch.object(wms_sessions, "credentials"),
                patch("dem_bot.seatalk.send_notification", return_value=True) as send,
            ):
                self.inbox.process_next(services)
                expected = {"group_id": "opaque-group==", "thread_id": f"message-{index}"}
                self.assertEqual(send.call_args.kwargs, expected)
                worker = bot.Worker(self.db, self.root, 50000, 20000000)
                with patch.object(
                    worker,
                    "_read_site",
                    return_value={"state": "sent", "detail": "ok", "result": []},
                ):
                    worker.tick()
                self.assertEqual(send.call_args.kwargs, expected)
            self.assertIsNone(bot.reply_destination.get())
        with closing(sqlite3.connect(self.db)) as cx, cx:
            bot.enqueue(cx, "manual-user", "VNDL")
            self.assertEqual(
                cx.execute(
                    "SELECT reply_thread_id FROM reconcile_jobs WHERE owner='manual-user'"
                ).fetchone()[0],
                "",
            )

    def test_seatalk_email_confirmation_is_limited_to_preparing_sender(self):
        actor_key = hashlib.sha256(b"group:employee-1").hexdigest()
        with closing(sqlite3.connect(self.db)) as cx, cx:
            mail_report._initialize(cx)
            cx.execute(
                """INSERT INTO pending_email_reports
                   (owner,report_path,created_at,state,sender,recipients,subject,authorized_actor)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (
                    "local-bot",
                    str(self.root / "report.xlsx"),
                    1,
                    "pending",
                    "owner@example.com",
                    '["owner@example.com"]',
                    "Report",
                    actor_key,
                ),
            )
        event = self.event("xác nhận gửi mail")
        event["event"]["message"]["sender"]["employee_code"] = "employee-2"
        self.assertEqual(self.inbox.handle_event(event), "queued")

        class Services:
            def execute(self, _command):
                raise AssertionError("A different sender must not confirm the email.")

        with patch("dem_bot.seatalk.send_notification", return_value=True) as send:
            self.assertTrue(self.inbox.process_next(Services()))
        self.assertIn("Chỉ người đã tạo phiếu", send.call_args.args[2])

    def test_seatalk_email_preparation_binds_confirmation_to_sender(self):
        self.assertEqual(self.inbox.handle_event(self.event("tạo phiếu gửi mail")), "queued")

        class Services:
            def execute(inner, _command):
                with closing(sqlite3.connect(self.db)) as cx, cx:
                    mail_report._initialize(cx)
                    cx.execute(
                        """INSERT INTO pending_email_reports
                           (owner,report_path,created_at,state,sender,recipients,subject)
                           VALUES(?,?,?,?,?,?,?)""",
                        (
                            "local-bot",
                            str(self.root / "report.xlsx"),
                            1,
                            "pending",
                            "owner@example.com",
                            '["owner@example.com"]',
                            "Report",
                        ),
                    )
                return {"ok": True, "message": "Prepared"}

        with patch("dem_bot.seatalk.send_notification", return_value=True):
            self.assertTrue(self.inbox.process_next(Services()))
        expected = hashlib.sha256(b"group:employee-1").hexdigest()
        self.assertTrue(mail_report.seatalk_sender_can_confirm(self.db, "local-bot", expected))

    def test_sdk_private_email_fallback_cannot_override_mismatched_employee(self):
        self.destination = {
            "enabled": True,
            "mode": "single",
            "app_id": "app-test",
            "employee_code": "owner",
            "recipient_email": "owner@example.com",
        }
        self.config()
        event = self.event()
        event["event_type"] = DIRECT_EVENT
        event["event"] = {
            "email": "OWNER@example.com",
            "employee_code": "other",
            "message": event["event"]["message"],
        }
        self.assertEqual(self.inbox.handle_event(event), "ignored")
        event["event"]["employee_code"] = ""
        self.assertEqual(self.inbox.handle_event(event), "queued")

    def test_malformed_and_nontext_events_are_ignored(self):
        events = [None, {}, {"event_type": GROUP_EVENT, "event": []}]
        event = self.event()
        event["event"]["message"]["tag"] = "image"
        events.append(event)
        event = self.event()
        event["event_id"] = ""
        events.append(event)
        event = self.event("x" * 513)
        events.append(event)
        for event in events:
            self.assertEqual(self.inbox.handle_event(event), "ignored")
        self.assertFalse(bot.status(self.db, "local-bot"))

    def test_disabled_source_never_queues_or_claims_a_delivery(self):
        (self.root / "bot.json").write_text(json.dumps({"enabled": False}))
        self.assertEqual(self.inbox.handle_event(self.event()), "disabled")
        self.assertFalse(bot.status(self.db, "local-bot"))

    def test_old_daily_pending_is_cancelled_but_new_manual_command_survives_restart(self):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute(
                "INSERT INTO reconcile_jobs(owner,site,generation,due,state) VALUES('local-bot','VNDB',1,0,'pending')"
            )
            bot.enqueue(cx, "manual-owner", "VNDL", now=0)
        bot.Worker(self.db, self.root, 100, 1000)
        self.assertEqual(bot.status(self.db, "local-bot")[0]["state"], "cancelled")
        self.assertEqual(bot.status(self.db, "manual-owner")[0]["state"], "pending")
        self.assertEqual(self.inbox.handle_event(self.event()), "queued")
        self.assertEqual({job["state"] for job in bot.status(self.db, "local-bot")}, {"pending"})

    def test_explicit_command_crossing_midnight_is_not_expired_by_old_daily_rules(self):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            bot.enqueue(cx, "local-bot", "VNDB", now=86390, origin="seatalk")
        worker = bot.Worker(self.db, self.root, 100, 1000)
        with (
            patch.object(wms_sessions, "credentials"),
            patch.object(
                bot, "read_sheets", side_effect=ValueError("fake unavailable source")
            ) as read,
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            worker.tick(now=86460)
        read.assert_called_once()
        send.assert_called_once()
        self.assertEqual(bot.status(self.db, "local-bot")[0]["state"], "error")

    def test_sdk_event_to_both_warehouse_checks_produces_separate_replies(self):
        class Socket:
            def __init__(self, frames):
                self.frames, self.sent = iter(frames), []

            def settimeout(self, _timeout):
                pass

            def recv(self):
                return json.dumps(next(self.frames, ""))

            def send(self, frame):
                self.sent.append(json.loads(frame))

            def close(self, **_kwargs):
                pass

        event = self.event()
        event["event_type"] = "new_message_received_from_group_chat"
        event["app_id"] = "app-test"
        event["event"]["message"]["sender"] = {"seatalk_id": "1239487273", "sender_type": 1}
        socket = Socket(
            [
                {"cmd": "register", "header": {"token": "test-token", "app_id": "app-test"}},
                {"cmd": "event", "header": {"callback_id": "callback-1"}, "data": event},
                {"cmd": "event", "header": {"callback_id": "callback-2"}, "data": event},
            ]
        )
        receiver = seatalk_receiver.SeatalkReceiver(
            self.db, self.root, "local-bot", connector=lambda *_args, **_kwargs: socket
        )
        with patch.object(seatalk_receiver.seatalk, "read_secret", return_value="test-secret"):
            with self.assertRaises(seatalk_receiver.ReceiverError):
                receiver._run_connection(
                    {"url": seatalk_receiver.DEFAULT_WEBSOCKET_URL, "app_id": "app-test"}
                )
        self.assertEqual([frame["cmd"] for frame in socket.sent], ["register", "ack", "ack"])
        self.assertEqual(len(bot.status(self.db, "local-bot")), 2)

        def read(config, directory, budget, site, **kwargs):
            return SheetSnapshot(
                (
                    SheetTab(
                        site + " - Dame BF",
                        [
                            ["Sku", "Location_id", "WMS Qty"],
                            ["001", site + "-DBC-01-01-11-01", "1"],
                        ],
                    ),
                )
            )

        def inventory(site, *_args, **_kwargs):
            return [
                {"sku": sku, "location": site + "-DBC-01-01-11-01", "quantity": 1}
                for sku in ("001", "002")
            ]

        worker = bot.Worker(self.db, self.root, 1000, 100000)
        with (
            patch.object(bot, "current_month", return_value=11),
            patch.object(wms_sessions, "credentials"),
            patch.object(bot, "read_sheets", side_effect=read),
            patch.object(
                bot.onhand_report,
                "fetch",
                side_effect=lambda directory, site, *args, **kwargs: inventory(
                    site, *args, **kwargs
                ),
            ),
            patch.object(bot.seatalk, "send_notification", return_value=True) as send,
        ):
            worker.tick()
            worker.tick()
        self.assertEqual(send.call_count, 2)
        messages = {call.args[1]: call.args[2] for call in send.call_args_list}
        self.assertEqual(set(messages), {"DEM đối chiếu VNDB", "DEM đối chiếu VNDL"})
        self.assertIn("VNDB-DBC-", messages["DEM đối chiếu VNDB"])
        self.assertNotIn("VNDL-DBC-", messages["DEM đối chiếu VNDB"])
        self.assertIn("VNDL-DBC-", messages["DEM đối chiếu VNDL"])
        self.assertNotIn("VNDB-DBC-", messages["DEM đối chiếu VNDL"])
