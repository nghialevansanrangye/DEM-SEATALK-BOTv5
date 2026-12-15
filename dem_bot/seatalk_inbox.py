"""Authorize, deduplicate and queue commands from an authenticated SeaTalk receiver."""

import hashlib
import json
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import threading
import time

from . import mail_report, reconcile_bot, seatalk, restart
from .commands import CommandError, default_registry

GROUP_EVENT = "new_mentioned_message_received_from_group_chat"
GROUP_EVENTS = (
    GROUP_EVENT,
    "new_message_received_from_group_chat",
    "new_message_received_from_thread",
)
DIRECT_EVENT = "message_from_bot_subscriber"


def _identifier(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 512
        and not any(ord(char) < 33 or ord(char) == 127 for char in value)
    )


def _is_review_confirmation(text):
    # Unaccented "dung" also means "dừng"; never treat it as approval.
    return isinstance(text, str) and text.strip().casefold() == "đúng"


def _parse_command(text, group):
    if not isinstance(text, str) or len(text) > 512:
        return None
    command = text.strip()
    registry = default_registry()
    try:
        registry.parse(command)
        return " ".join(command.split())
    except CommandError:
        pass
    from .natural_commands import looks_like_request

    if _is_review_confirmation(command):
        return "đúng"

    if not group and looks_like_request(command):
        return " ".join(command.split())
    if not group or not command.startswith("@"):
        return None
    candidates = [command[boundary.end() :].strip() for boundary in re.finditer(r"\s+", command)]
    for candidate in candidates:
        try:
            registry.parse(candidate)
        except CommandError:
            continue
        return " ".join(candidate.split())
    for candidate in candidates:
        if looks_like_request(candidate):
            return " ".join(candidate.split())
        if _is_review_confirmation(candidate):
            return "đúng"
    return None


class CommandInbox:
    def __init__(self, db, data_dir, owner, owner_resolver=None, privacy_url=None):
        self.db, self.data_dir, self.owner = db, Path(data_dir), owner
        self.owner_resolver, self.privacy_url = owner_resolver, privacy_url
        from .conversation import Conversation

        self.conversation = Conversation(self.data_dir)
        with closing(sqlite3.connect(db)) as cx, cx:
            reconcile_bot.initialize(cx)
            cx.execute("""CREATE TABLE IF NOT EXISTS seatalk_requests (
                request_key TEXT PRIMARY KEY, received_at REAL NOT NULL)""")
            cx.execute("""CREATE TABLE IF NOT EXISTS seatalk_command_jobs (
                request_key TEXT PRIMARY KEY, command_text TEXT NOT NULL,
                received_at REAL NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                detail TEXT NOT NULL DEFAULT '', actor_key TEXT NOT NULL DEFAULT '',
                reply_group_id TEXT NOT NULL DEFAULT '',
                reply_thread_id TEXT NOT NULL DEFAULT '')""")
            cx.execute("""CREATE TABLE IF NOT EXISTS seatalk_command_reviews (
                actor_key TEXT NOT NULL, group_id TEXT NOT NULL,
                owner TEXT NOT NULL, thread_id TEXT NOT NULL,
                command_text TEXT NOT NULL, expires_at REAL NOT NULL,
                PRIMARY KEY(actor_key,group_id))""")
            columns = {row[1] for row in cx.execute("PRAGMA table_info(seatalk_command_jobs)")}
            # SQLite includes rowid in secondary indexes, preserving FIFO ties.
            cx.execute("""CREATE INDEX IF NOT EXISTS seatalk_jobs_state_received
                       ON seatalk_command_jobs(state, received_at)""")
            if "actor_key" not in columns:
                cx.execute(
                    "ALTER TABLE seatalk_command_jobs "
                    "ADD COLUMN actor_key TEXT NOT NULL DEFAULT ''"
                )
            if "reply_group_id" not in columns:
                cx.execute(
                    "ALTER TABLE seatalk_command_jobs "
                    "ADD COLUMN reply_group_id TEXT NOT NULL DEFAULT ''"
                )
            if "reply_thread_id" not in columns:
                cx.execute(
                    "ALTER TABLE seatalk_command_jobs "
                    "ADD COLUMN reply_thread_id TEXT NOT NULL DEFAULT ''"
                )
            cx.execute("""UPDATE seatalk_command_jobs SET state='error',
                   detail='Bot đã dừng trước khi hoàn tất; hãy gửi lại lệnh.'
                   WHERE state='running'""")
        self.stop_event = threading.Event()
        self.thread = None

    def start(self):
        if (self.thread is None or not self.thread.is_alive()) and not self.stop_event.is_set():
            self.thread = threading.Thread(
                target=self.run, daemon=True, name="SeaTalk-command-worker"
            )
            self.thread.start()
        return self

    def stop(self, timeout=5):
        self.stop_event.set()
        self.conversation.clear()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout)
        return self.thread is None or not self.thread.is_alive()

    def _claim(self):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute("BEGIN IMMEDIATE")
            row = cx.execute("""SELECT request_key,command_text,actor_key,
                   reply_group_id,reply_thread_id FROM seatalk_command_jobs
                   WHERE state='pending' ORDER BY received_at,rowid LIMIT 1""").fetchone()
            if row:
                updated = cx.execute(
                    "UPDATE seatalk_command_jobs SET state='running' WHERE request_key=? AND state='pending'",
                    (row[0],),
                )
                if updated.rowcount == 0:
                    return None
            return row

    def _finish(self, request_key, state, detail):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute(
                "UPDATE seatalk_command_jobs SET state=?,detail=? WHERE request_key=? AND state='running'",
                (state, detail, request_key),
            )

    def _clear_review(self, actor_key, group_id):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute(
                "DELETE FROM seatalk_command_reviews WHERE actor_key=? AND group_id=?",
                (actor_key, group_id),
            )

    def _save_review(self, actor_key, group_id, owner, thread_id, command):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute(
                "DELETE FROM seatalk_command_reviews WHERE expires_at<=?", (time.time(),)
            )
            cx.execute(
                """INSERT INTO seatalk_command_reviews
                   (actor_key,group_id,owner,thread_id,command_text,expires_at)
                   VALUES(?,?,?,?,?,?) ON CONFLICT(actor_key,group_id) DO UPDATE SET
                   owner=excluded.owner,thread_id=excluded.thread_id,
                   command_text=excluded.command_text,expires_at=excluded.expires_at""",
                (actor_key, group_id, owner, thread_id, command, time.time() + 300),
            )

    def _take_review(self, actor_key, group_id, owner, thread_id):
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute("BEGIN IMMEDIATE")
            row = cx.execute(
                """SELECT command_text FROM seatalk_command_reviews
                   WHERE actor_key=? AND group_id=? AND owner=? AND thread_id=?
                   AND expires_at>?""",
                (actor_key, group_id, owner, thread_id, time.time()),
            ).fetchone()
            if row:
                cx.execute(
                    "DELETE FROM seatalk_command_reviews WHERE actor_key=? AND group_id=?",
                    (actor_key, group_id),
                )
            return row[0] if row else None

    @staticmethod
    def _format_response(command, result):
        lines = ["DEM Bot", result.get("message", "Đã nhận yêu cầu.")]
        data = result.get("data") if isinstance(result, dict) else None
        if not result.get("ok"):
            return "\n".join(lines)
        if isinstance(data, dict) and isinstance(data.get("commands"), list):
            for item in data["commands"]:
                examples = " · ".join(item.get("examples", []))
                lines.append(f"{item.get('description', '')}: {examples}")
        elif isinstance(data, dict) and command in ("trạng thái", "status"):
            trigger = data.get("trigger", {})
            lines.append(
                "Nhận lệnh: "
                + ("đã bật" if trigger.get("enabled") else "chưa bật")
                + "; lệnh: "
                + str(trigger.get("command", "check gap"))
                + "."
            )
            for site, state in data.get("wms", {}).items():
                lines.append(
                    f"{site}: "
                    + ("đã kết nối" if state.get("connected") else "chưa xác nhận phiên")
                )
        elif isinstance(data, dict) and isinstance(data.get("rows"), list):
            for row in data["rows"][:8]:
                lines.append(
                    f"{row.get('sku', '')} · {row.get('location', '')} · Qty {row.get('quantity', '')}"
                )
            if data.get("truncated") or data.get("count", 0) > 8:
                lines.append(f"Hiển thị tối đa 8 trong {data.get('count', 0)} dòng.")
        return "\n".join(line for line in lines if line)

    def run(self):
        from .services import BotServices

        services = BotServices(
            self.db,
            self.data_dir,
            self.owner,
            50000,
            20 * 1024 * 1024,
        )
        while not self.stop_event.is_set():
            if not self.process_next(services):
                self.stop_event.wait(0.25)

    # Các lệnh xử lý nhanh — không cần gửi tin "Đang xử lý"
    _QUICK_COMMANDS = {"help", "status", "workspace.open"}

    def _send_ack(self, command, reply_group_id, reply_thread_id):
        """Gửi tin xác nhận tức thì để người dùng biết bot đang chạy."""
        _ACK = {
            "email.prepare": "⏳ Đang tạo phiếu gửi mail...",
            "email.confirm": "⏳ Đang xác nhận và gửi mail...",
            "bot.restart": "⏳ Đang chuẩn bị khởi động lại bot...",
        }
        try:
            command_id = default_registry().parse(command).command_id
        except CommandError:
            command_id = None
        if command_id in self._QUICK_COMMANDS:
            return
        ack_text = _ACK.get(command_id, f"⏳ Đang xử lý lệnh: {command}...")
        reply = (
            {"group_id": reply_group_id, "thread_id": reply_thread_id}
            if reply_group_id and reply_thread_id
            else {}
        )
        try:
            seatalk.send_notification(self.data_dir, "DEM Bot", ack_text, **reply)
        except Exception:
            pass  # Không làm gián đoạn luồng chính nếu gửi ack thất bại

    def process_next(self, services):
        job = self._claim()
        if not job:
            return False
        request_key, command, actor_key, reply_group_id, reply_thread_id = job
        # Gửi xác nhận tức thì để người dùng biết bot đã nhận lệnh
        self._send_ack(command, reply_group_id, reply_thread_id)
        try:
            try:
                exact_id = default_registry().parse(command).command_id
            except CommandError:
                exact_id = None
            owner = self.owner
            shared = self.owner_resolver is not None
            if shared:
                resolved = self.owner_resolver(actor_key)
                if resolved is not None and (
                    not isinstance(resolved, str)
                    or not resolved.startswith("shared-")
                    or len(resolved) > 128
                ):
                    raise ValueError("Invalid mapped dashboard owner.")
                if resolved is not None:
                    from .services import BotServices

                    owner = resolved
                    services = BotServices(self.db, self.data_dir, owner, 50000, 20 * 1024 * 1024)
                elif exact_id not in ("help", "status", "workspace.open"):
                    result = {
                        "ok": False,
                        "message": "Chưa liên kết tài khoản SeaTalk hoặc tài khoản không có quyền thao tác.",
                    }
                    services = None
            command_id = exact_id
            chat_key = None
            if services is not None and self.conversation.enabled():
                from .conversation import account_scope

                chat_key = (account_scope(self.data_dir, owner), actor_key, reply_group_id, reply_thread_id)
                routed = self.conversation.route(chat_key, command, default_registry())
                if isinstance(routed, dict):
                    self._clear_review(actor_key, reply_group_id)
                    result = routed
                    services = None
                else:
                    command = routed
            if services is not None:
                from .natural_commands import ReviewRequired, resolve

                if _is_review_confirmation(command):
                    pending = self._take_review(
                        actor_key, reply_group_id, owner, reply_thread_id
                    )
                    if pending is None:
                        result = {"ok": False, "code": "review_missing",
                                  "message": "Không có yêu cầu đang chờ trong luồng này hoặc đã quá 5 phút."}
                        services = None
                    else:
                        command = pending
                else:
                    self._clear_review(actor_key, reply_group_id)

                if services is not None:
                    try:
                        canonical, request = resolve(command, default_registry())
                    except ReviewRequired as error:
                        self._save_review(
                            actor_key, reply_group_id, owner, reply_thread_id, error.command
                        )
                        result = {"ok": False, "code": error.code, "message": str(error)}
                        services = None
                    except CommandError as error:
                        result = {"ok": False, "code": error.code, "message": str(error)}
                        services = None
                    else:
                        command_id = request.command_id
                        command = canonical
            if services is None:
                pass
            elif command_id == "bot.restart":
                if shared:
                    result = {
                        "ok": False,
                        "message": "Không hỗ trợ khởi động lại máy chủ dùng chung qua SeaTalk.",
                    }
                elif any(job["state"] == "running" for job in reconcile_bot.status(self.db, owner)):
                    result = {
                        "ok": False,
                        "message": "Bot đang đối chiếu. Chờ xử lý xong rồi gửi cập nhật bot.",
                    }
                else:
                    result = restart.prepare()
            elif (
                not shared
                and command_id == "email.confirm"
                and not mail_report.seatalk_sender_can_confirm(self.db, owner, actor_key)
            ):
                from . import handover_mail

                spx_creator = handover_mail.actor_can_confirm(self.data_dir, owner, actor_key)
                result = {
                    "ok": False,
                    "message": (
                        "Bạn là người tạo phiếu SPX. Lệnh xác nhận gửi mail đang dành cho phiếu WH. "
                        "Để gửi phiếu SPX vừa đối soát, gõ: xác nhận gửi mail SPX"
                        if spx_creator
                        else "Chỉ người đã tạo phiếu gửi mail mới được xác nhận gửi trong SeaTalk."
                    ),
                }
            else:
                from . import handover_mail

                if (
                    not shared
                    and command_id == "handover.confirm"
                    and not handover_mail.actor_can_confirm(self.data_dir, owner, actor_key)
                ):
                    result = {
                        "ok": False,
                        "message": "Chưa có quyền xác nhận báo cáo SPX. Gửi đối soát SPX để tạo báo cáo mới bằng tài khoản này.",
                    }
                else:
                    result = None
                token = reconcile_bot.reply_destination.set(
                    (reply_group_id, reply_thread_id)
                    if reply_group_id and reply_thread_id
                    else None
                )
                from . import ri_qc

                qc_actor_token = ri_qc.request_actor.set(actor_key)
                try:
                    if result is None:
                        result = services.execute(command)
                        if chat_key is not None:
                            self.conversation.remember(chat_key, command, result)
                finally:
                    ri_qc.request_actor.reset(qc_actor_token)
                    reconcile_bot.reply_destination.reset(token)
                if not shared and command_id == "email.prepare" and result.get("ok"):
                    mail_report.authorize_seatalk_sender(self.db, owner, actor_key)
                if not shared and command_id == "handover.compare" and result.get("ok"):
                    handover_mail.authorize_actor(self.data_dir, owner, actor_key)
            if self.privacy_url and result.get("code") in {
                "clarification_required", "unknown_command", "ai_not_configured",
                "ai_unavailable", "ai_interpretation_failed", "ai_busy", "review_required", "review_missing", "ai_chat", "ai_review",
            }:
                response = "DEM Bot\n" + result.get("message", "Chưa hiểu yêu cầu.")
            elif self.privacy_url:
                response = (
                    "DEM Bot\n"
                    + ("Đã xử lý yêu cầu." if result.get("ok") else "Chưa thực hiện được yêu cầu.")
                    + " Mở dashboard nội bộ để xem kết quả:\n"
                    + self.privacy_url
                )
            else:
                response = self._format_response(command, result)
            reply = (
                {"group_id": reply_group_id, "thread_id": reply_thread_id}
                if reply_group_id and reply_thread_id
                else {}
            )
            responses = (
                result.get("seatalk_messages")
                if command_id == "handover.compare" and result.get("ok") and not self.privacy_url
                else None
            ) or [response]
            for text in responses:
                # Keep the complete mail preview; split long lists rather than truncate them.
                for start in range(0, len(text), 1500):
                    if not seatalk.send_notification(
                        self.data_dir, "DEM Bot", text[start : start + 1500], **reply
                    ):
                        raise RuntimeError("SeaTalk response destination is disabled.")
        except Exception:
            self._finish(
                request_key,
                "error",
                "Không xử lý hoặc gửi được phản hồi SeaTalk; kiểm tra cấu hình rồi gửi lại lệnh.",
            )
        else:
            self._finish(request_key, "sent", "SeaTalk đã chấp nhận phản hồi.")
            if command_id == "bot.restart" and result.get("ok"):
                self.stop_event.set()
                restart.commit()
        return True

    def handle_event(self, envelope):
        """Return only after durable commit; transport can then acknowledge.

        This method does not authenticate a socket/webhook by itself. Its only
        caller must be the configured authenticated SeaTalk receiver.
        """
        if not isinstance(envelope, dict):
            return "ignored"
        config = seatalk.load_config(self.data_dir)
        if config is None or not reconcile_bot.settings(self.data_dir).get("enabled"):
            return "disabled"
        if envelope.get("app_id", config["app_id"]) != config["app_id"]:
            return "ignored"
        event_type, event = envelope.get("event_type"), envelope.get("event")
        if event_type not in (DIRECT_EVENT, *GROUP_EVENTS) or not isinstance(event, dict):
            return "ignored"
        message = event.get("message")
        if not isinstance(message, dict) or message.get("tag") != "text":
            return "ignored"
        sender = message.get("sender", {})
        if not isinstance(sender, dict):
            return "ignored"
        if str(sender.get("sender_type", "")) == "2" or sender.get("is_bot") is True:
            return "ignored"
        group = event_type in GROUP_EVENTS
        if group:
            destination = event.get("group_id")
            if config.get("mode", "single") != "group" or destination != config.get("group_id"):
                return "ignored"
            actor = next(
                (
                    sender[key]
                    for key in ("employee_code", "seatalk_id")
                    if _identifier(sender.get(key))
                ),
                None,
            )
            if actor is None:
                return "ignored"
        else:
            destination = event.get("employee_code")
            if config.get("mode", "single") != "single":
                return "ignored"
            expected = config.get("employee_code")
            if destination:
                if destination != expected:
                    return "ignored"
            else:
                email, expected_email = event.get("email"), config.get("recipient_email")
                if (
                    not isinstance(email, str)
                    or not isinstance(expected_email, str)
                    or email.casefold() != expected_email.casefold()
                ):
                    return "ignored"
                destination = expected
            actor = next(
                (
                    sender[key]
                    for key in ("employee_code", "seatalk_id")
                    if _identifier(sender.get(key))
                ),
                destination,
            )
        text = message.get("text")
        command = _parse_command(
            (text.get("plain_text") or text.get("content")) if isinstance(text, dict) else None,
            group,
        )
        if command is None and self.conversation.enabled():
            plain = (text.get("plain_text") or text.get("content")) if isinstance(text, dict) else None
            if isinstance(plain, str) and 0 < len(plain.strip()) <= 512:
                # Never turn ordinary group chatter into requests. Mention events
                # are addressed to the bot by the authenticated SeaTalk transport.
                context_actor = hashlib.sha256(
                    (("group:" if group else "direct:") + actor).encode("utf-8")
                ).hexdigest()
                in_conversation = self.conversation.active_channel(
                    context_actor, destination if group else "", message.get("thread_id", "")
                )
                if not group or event_type == GROUP_EVENT or in_conversation:
                    command = plain.strip()
        if command is None:
            return "ignored"
        event_id, message_id = envelope.get("event_id"), message.get("message_id")
        if not _identifier(event_id) or not _identifier(destination):
            return "ignored"
        reply_group_id = destination if group else ""
        incoming_thread = message.get("thread_id")
        reply_thread_id = (
            incoming_thread
            if group and seatalk.valid_thread_id(incoming_thread)
            else message_id if group and seatalk.valid_thread_id(message_id) else ""
        )
        if event_type == "new_message_received_from_thread" and not seatalk.valid_thread_id(
            incoming_thread
        ):
            return "ignored"
        identity = message_id if _identifier(message_id) else event_id
        request_key = hashlib.sha256(
            json.dumps(
                [config["app_id"], "group" if group else "direct", destination, identity],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        actor_key = hashlib.sha256(
            (("group:" if group else "direct:") + actor).encode("utf-8")
        ).hexdigest()
        if _is_review_confirmation(command):
            with closing(sqlite3.connect(self.db)) as cx:
                if cx.execute(
                    "SELECT 1 FROM seatalk_requests WHERE request_key=?", (request_key,)
                ).fetchone():
                    return "duplicate"
                pending = cx.execute(
                    """SELECT 1 FROM seatalk_command_reviews
                       WHERE actor_key=? AND group_id=? AND thread_id=? AND expires_at>?""",
                    (actor_key, reply_group_id, reply_thread_id, time.time()),
                ).fetchone()
            if pending is None and not (
                self.conversation.enabled()
                and self.conversation.active_channel(actor_key, reply_group_id, reply_thread_id)
            ):
                return "ignored"
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute("BEGIN IMMEDIATE")
            inserted = cx.execute(
                "INSERT OR IGNORE INTO seatalk_requests(request_key,received_at) VALUES(?,?)",
                (request_key, time.time()),
            ).rowcount
            if not inserted:
                return "duplicate"
            try:
                exact_id = default_registry().parse(command).command_id
            except CommandError:
                exact_id = None
            if self.owner_resolver is None and exact_id == "inventory.reconcile_all":
                cx.execute(
                    "DELETE FROM seatalk_command_reviews WHERE actor_key=? AND group_id=?",
                    (actor_key, reply_group_id),
                )
                now = time.time()
                for site in ("VNDB", "VNDL"):
                    reconcile_bot.enqueue(
                        cx,
                        self.owner,
                        site,
                        now=now,
                        origin="seatalk",
                        reply_group_id=reply_group_id,
                        reply_thread_id=reply_thread_id,
                    )
            else:
                cx.execute(
                    """INSERT INTO seatalk_command_jobs
                       (request_key,command_text,received_at,actor_key,
                        reply_group_id,reply_thread_id) VALUES(?,?,?,?,?,?)""",
                    (
                        request_key,
                        command,
                        time.time(),
                        actor_key,
                        reply_group_id,
                        reply_thread_id,
                    ),
                )
        # Local check gap bypasses the command worker, so acknowledge here
        # after the durable enqueue commits. Duplicate callbacks returned above.
        if self.owner_resolver is None and exact_id == "inventory.reconcile_all":
            self.conversation.clear_actor_group(actor_key, reply_group_id)
            self._send_ack(command, reply_group_id, reply_thread_id)
        return "queued"
