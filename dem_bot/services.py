"""Application use cases; transport adapters pass text here instead of business logic."""

from contextlib import closing
import math
import sqlite3
import time

from . import mail_report, reconcile_bot, ri_report, wms_search, wms_sessions
from .commands import CommandError, default_registry
from .natural_commands import ReviewRequired, resolve
from .handover_draft import serialized

MAX_DISPLAY_ROWS = 100


class BotServices:
    def __init__(self, db, data_dir, owner, max_rows, max_bytes, registry=None):
        self.db, self.data_dir, self.owner = db, data_dir, owner
        self.max_rows, self.max_bytes = max_rows, max_bytes
        self.registry = registry or default_registry()
        self._handlers = {
            "help": self._help,
            "status": self._status,
            "inventory.reconcile": self._reconcile,
            "inventory.reconcile_all": self._reconcile_all,
            "inventory.reconcile_chat": self._reconcile_chat,
            "location.check": self._check_location,
            "email.prepare": self._prepare_email,
            "handover.compare": self._compare_handover,
            "handover.confirm": self._confirm_handover,
            "email.confirm": self._confirm_email,
            "email.threads": self._mail_threads,
            "email.thread_select": self._mail_threads,
            "report.export": self._export_report,
            "report.mail_orders": self._mail_orders,
            "ri.rack": self._rack,
            **{
                key: self._qc
                for key in (
                    "ri.qc.preview",
                    "ri.qc.resolve",
                    "ri.qc.good",
                    "ri.qc.damage",
                    "ri.qc.replace",
                    "ri.qc.run",
                    "ri.qc.status",
                    "ri.qc.clear",
                    "ri.qc.stop",
                    "ri.qc.remove_order",
                    "ri.qc.remove_entry",
                )
            },
        }
        with closing(sqlite3.connect(self.db)) as cx, cx:
            reconcile_bot.initialize(cx)

    def status(self):
        config = reconcile_bot.settings(self.data_dir)
        return {
            "jobs": reconcile_bot.status(self.db, self.owner),
            "trigger": {
                "mode": "command",
                "command": "check gap",
                "enabled": bool(config.get("enabled")),
                "sites": config.get("sites", config.get("daily_sites", ["VNDB", "VNDL"])),
            },
        }

    def execute(self, text):
        try:
            _, request = resolve(text, self.registry)
        except ReviewRequired as error:
            return {
                "ok": False, "command": None, "code": error.code,
                "message": f"Tôi hiểu yêu cầu là: {error.command}\nGửi lại lệnh trên để thực hiện.",
            }
        except CommandError as error:
            return {"ok": False, "command": None, "code": error.code, "message": str(error)}
        handler = self._handlers.get(request.command_id)
        if handler is None:
            return {
                "ok": False,
                "command": request.command_id,
                "code": "unavailable_command",
                "message": "Chức năng chưa được nối với dịch vụ xử lý.",
            }
        token = wms_sessions.request_owner.set(self.owner)
        try:
            if request.command_id in ("inventory.reconcile", "location.check"):
                with wms_sessions.warehouse_scope(request.site):
                    return handler(request)
            return handler(request)
        except CommandError as error:
            return {
                "ok": False,
                "command": request.command_id,
                "code": error.code,
                "message": str(error),
            }
        except wms_sessions.WmsSessionError as error:
            return {
                "ok": False,
                "command": request.command_id,
                "code": "wms_session_failed",
                "message": str(error),
            }
        except Exception:
            # WMS/service exceptions can include URLs, company rows or credentials.
            return {
                "ok": False,
                "command": request.command_id,
                "code": "operation_failed",
                "message": "Chưa thực hiện được lệnh. Kiểm tra kết nối WMS đúng kho và cấu hình bot.",
            }
        finally:
            wms_sessions.request_owner.reset(token)

    def _qc(self, request):
        from . import ri_qc

        return ri_qc.execute(self.db, self.owner, request)

    def _rack(self, request):
        from . import ri_putaway
        from .ri_filter import RiFilterError

        try:
            return ri_putaway.run(self.data_dir, request.device_id, request.site)
        except (ri_putaway.PutawayError, RiFilterError) as error:
            raise CommandError("putaway_failed", str(error)) from None

    def _help(self, request):
        return {
            "ok": True,
            "command": request.command_id,
            "message": "Bot hiện hiểu các mẫu dưới đây, có thể dùng tiếng Việt không dấu.",
            "data": {"commands": self.registry.describe()},
        }

    @serialized
    def _compare_handover(self, request):
        from . import handover
        from .handover_mail import pending_path
        from datetime import datetime

        try:
            # A failed new comparison must never leave an older report ready to send.
            pending_path(self.data_dir, self.owner).unlink(missing_ok=True)
            day = (
                datetime.strptime(request.done_date, "%d/%m/%Y").date()
                if request.done_date
                else None
            )
            return handover.run(self.data_dir, day=day, owner=self.owner)
        except mail_report.MailReportError as error:
            raise CommandError("handover_error", str(error)) from None

    def _confirm_handover(self, request):
        from .handover_mail import confirm

        try:
            return confirm(self.data_dir, self.owner)
        except mail_report.MailReportError as error:
            raise CommandError("handover_mail_error", str(error)) from None

    def _status(self, request):
        return {
            "ok": True,
            "command": request.command_id,
            "message": "Gửi check gap để đối chiếu VNDB và VNDL; kết quả trả tại chat đang sử dụng. SeaTalk là kết nối tùy chọn.",
            "data": self.status(),
        }

    def _reconcile(self, request):
        if reconcile_bot.reply_destination.get() is None:
            return self._reconcile_chat(request)
        if not reconcile_bot.settings(self.data_dir).get("enabled"):
            raise CommandError("bot_disabled", "Thiết lập và bật bot trước khi yêu cầu đối chiếu.")
        # Avoid accepting a manual job that cannot currently use its warehouse.
        wms_sessions.credentials(request.site)
        with closing(sqlite3.connect(self.db)) as cx, cx:
            reconcile_bot.enqueue(cx, self.owner, request.site, delay=0)
        return {
            "ok": True,
            "command": request.command_id,
            "message": "Đã xếp lịch đối chiếu ngay "
            + request.site
            + "; báo cáo sẽ gửi qua SeaTalk.",
            "data": {"site": request.site, "jobs": reconcile_bot.status(self.db, self.owner)},
        }

    def _reconcile_all(self, request):
        if reconcile_bot.reply_destination.get() is None:
            return self._reconcile_chat(request)
        if not reconcile_bot.settings(self.data_dir).get("enabled"):
            raise CommandError("bot_disabled", "Thiết lập và bật bot trước khi yêu cầu đối chiếu.")
        sessions = wms_sessions.status(self.owner)
        if not any(
            value.get("connected") or value.get("can_switch") for value in sessions.values()
        ):
            wms_sessions.initialize_session()
            sessions = wms_sessions.status(self.owner)
        if not any(
            value.get("connected") or value.get("can_switch") for value in sessions.values()
        ):
            raise CommandError(
                "wms_disconnected", "Mở WMS và đăng nhập trước khi đối chiếu hai kho."
            )
        now = time.time()
        with closing(sqlite3.connect(self.db)) as cx, cx:
            for site in ("VNDB", "VNDL"):
                reconcile_bot.enqueue(cx, self.owner, site, now=now, delay=0)
        return {
            "ok": True,
            "command": request.command_id,
            "message": "Đã xếp lịch đối chiếu VNDB và VNDL; gửi một báo cáo SeaTalk tổng hợp.",
            "data": {"sites": ["VNDB", "VNDL"], "jobs": reconcile_bot.status(self.db, self.owner)},
        }

    def _reconcile_chat(self, request):
        sites = (request.site,) if request.site else ("VNDL", "VNDB")
        try:
            result = reconcile_bot.run_for_chat(
                self.data_dir, self.max_rows, self.max_bytes, sites=sites
            )
        except ValueError as error:
            raise CommandError("reconcile_failed", str(error)) from None
        return {
            "ok": result["ok"],
            "command": request.command_id,
            "message": result["message"],
            "data": {"sites": list(sites)},
        }

    def _check_location(self, request):
        wms_sessions.credentials(request.site)
        payload = wms_search.search(
            request.site,
            [request.location],
            self.max_rows,
            self.max_bytes,
            force=True,
        )
        if payload.get("site", request.site) != request.site or not isinstance(
            payload.get("rows"), list
        ):
            raise ValueError("Invalid WMS location result.")
        rows, total = [], 0.0
        count = 0
        for item in payload["rows"]:
            location = str(item["location"]).upper()
            if location.split("-")[0] != request.site:
                raise ValueError("Wrong WMS warehouse.")
            if location != request.location:
                continue
            quantity = float(item["quantity"])
            if quantity < 0 or not math.isfinite(quantity):
                raise ValueError("Invalid WMS quantity.")
            total += quantity
            count += 1
            if len(rows) < MAX_DISPLAY_ROWS:
                rows.append(
                    {
                        "sku": str(item["sku"])[:200],
                        "location": location,
                        "quantity": quantity,
                        "name": str(item.get("name", ""))[:300],
                    }
                )
        if not math.isfinite(total):
            raise ValueError("Invalid total quantity.")
        return {
            "ok": True,
            "command": request.command_id,
            "message": f"{request.location}: {count} dòng tồn, tổng On-hand Qty {total:g}.",
            "data": {
                "site": request.site,
                "location": request.location,
                "rows": rows,
                "count": count,
                "total_quantity": total,
                "shown": len(rows),
                "truncated": count > len(rows),
            },
        }

    def _prepare_email(self, request):
        try:
            return mail_report.prepare(self.db, self.data_dir, self.owner)
        except mail_report.MailReportError as error:
            raise CommandError("email_report_error", str(error)) from None

    def _mail_threads(self, request):
        from . import mail_threads

        try:
            if request.command_id == "email.thread_select":
                return mail_threads.select_choice(
                    self.db, self.data_dir, self.owner, (request.args or {}).get("choice")
                )
            return mail_threads.list_choices(self.db, self.data_dir, self.owner, request.done_date)
        except mail_report.MailReportError as error:
            raise CommandError("email_thread_error", str(error)) from None

    def _mail_orders(self, request):
        from . import ri_mail_orders
        from .ri_filter import RiFilterError

        if not request.done_date:
            return {"ok": False, "command": request.command_id,
                    "code": "missing_date",
                    "message": "Bạn muốn lấy đơn ngày nào? Ví dụ: đơn 18/12/2026."}
        try:
            return ri_mail_orders.run(
                self.data_dir, request.args.get("route"), request.done_date, request.site
            )
        except RiFilterError as error:
            raise CommandError("mail_orders_failed", str(error)) from None

    def _export_report(self, request):
        try:
            options = {}
            if (request.args or {}).get("restore"):
                options["restore"] = True
            if (request.args or {}).get("preview"):
                options["preview"] = True
            if request.export_days != 30:
                options["export_days"] = request.export_days
                options["filters"] = request.filters
            if request.filters is not None:
                options["filters"] = request.filters
            if request.return_3pl:
                options["return_3pl"] = request.return_3pl
            if request.done_date:
                options["done_date"] = request.done_date
            return ri_report.run(self.data_dir, request.site, **options)
        except ri_report.ReportError as error:
            raise CommandError("report_export_error", str(error)) from None

    def _confirm_email(self, request):
        try:
            return mail_report.confirm(self.db, self.data_dir, self.owner)
        except mail_report.MailReportError as error:
            raise CommandError("email_send_error", str(error)) from None
