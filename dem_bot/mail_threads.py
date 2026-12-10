"""Account-bound report thread choices shared by desktop and text commands."""

from contextlib import closing
from datetime import datetime
import re
import secrets
import sqlite3
import time

from .mail_types import MailReportError


def _initialize(cx):
    cx.execute("""CREATE TABLE IF NOT EXISTS email_thread_selection (
        sender TEXT NOT NULL, month TEXT NOT NULL, thread_id TEXT NOT NULL,
        PRIMARY KEY(sender,month))""")
    cx.execute("""CREATE TABLE IF NOT EXISTS email_thread_offers (
        choice TEXT PRIMARY KEY, owner TEXT NOT NULL, sender TEXT NOT NULL,
        month TEXT NOT NULL, thread_id TEXT NOT NULL, expires REAL NOT NULL)""")


def preferences(db, sender):
    from .mail_report import _initialize as initialize_mail

    with closing(sqlite3.connect(db)) as cx, cx:
        initialize_mail(cx)
        _initialize(cx)
        result = {
            month: {"thread_id": thread, "explicit": False}
            for month, thread in cx.execute(
                "SELECT month,thread_id FROM email_month_threads WHERE lower(sender)=? AND state='ready' AND thread_id!=''",
                (sender.casefold(),),
            )
        }
        result.update(
            {
                month: {"thread_id": thread, "explicit": True}
                for month, thread in cx.execute(
                    "SELECT month,thread_id FROM email_thread_selection WHERE sender=?",
                    (sender.casefold(),),
                )
            }
        )
        return result


def list_choices(db, directory, owner, day=None):
    from . import mail_report as mail

    try:
        report_date = datetime.strptime(day, "%d/%m/%Y").date() if day else mail._today()
    except (ValueError, TypeError):
        raise MailReportError("Ngày không hợp lệ; dùng dd/mm/yyyy.") from None
    config = mail._configuration(directory)
    if config.get("sender_policy") != "account":
        raise MailReportError(
            "Kết nối lại Gmail của bạn trong Cài đặt để chọn luồng riêng theo tài khoản."
        )
    sender = config["sender"].casefold()
    # Search needs modify/read scope, not metadata-only credentials.
    scopes = (mail.GMAIL_MODIFY_SCOPE, *mail.IDENTITY_SCOPES)
    with mail._authorized_session(mail._sender_token(directory, config), scopes) as session:
        mail._check_gmail_identity(session, sender)
        dates = sorted(
            {
                f"{month}{sep}{report_date.year}"
                for month in (str(report_date.month), f"{report_date.month:02}")
                for sep in (".", "/", "-")
            }
        )
        query = "{" + " ".join(f'subject:"{value}"' for value in dates) + "}"
        page_token = None
        candidates = {}
        seen = set()
        for _ in range(5):
            params = {"q": query, "maxResults": 100, "fields": "threads(id),nextPageToken"}
            if page_token:
                params["pageToken"] = page_token
            page = mail._gmail_metadata_get(session, "threads", params, "tìm luồng báo cáo")
            items = page.get("threads", [])
            if not isinstance(items, list):
                raise MailReportError("Gmail trả danh sách luồng không hợp lệ.")
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                    raise MailReportError("Gmail trả mã luồng không hợp lệ.")
                if item["id"] in seen:
                    continue
                seen.add(item["id"])
                if len(seen) > 100:
                    raise MailReportError(
                        "Có quá nhiều luồng cùng tháng; gắn nhãn WH vào luồng báo cáo cần dùng rồi tạo phiếu."
                    )
                thread = mail._latest_thread_message(session, item["id"])
                if thread and mail._subject_month(thread["subject"]) == report_date.strftime(
                    "%Y-%m"
                ):
                    candidates[item["id"]] = thread
            page_token = page.get("nextPageToken")
            if not page_token:
                break
        if page_token or len(candidates) > 50:
            raise MailReportError("Có quá nhiều luồng cùng tháng để hiển thị; chưa lưu lựa chọn.")
    if mail._configuration(directory)["sender"].casefold() != sender:
        raise MailReportError("Gmail đã đổi trong lúc tìm luồng. Hãy tìm lại.")
    choices = []
    with closing(sqlite3.connect(db)) as cx, cx:
        _initialize(cx)
        cx.execute(
            "DELETE FROM email_thread_offers WHERE expires<? OR (owner=? AND sender=?)",
            (time.time(), owner, sender),
        )
        for thread in sorted(
            candidates.values(), key=lambda item: item["internal_date"], reverse=True
        ):
            choice = secrets.token_hex(8)
            cx.execute(
                "INSERT INTO email_thread_offers VALUES(?,?,?,?,?,?)",
                (
                    choice,
                    owner,
                    sender,
                    report_date.strftime("%Y-%m"),
                    thread["thread_id"],
                    time.time() + 900,
                ),
            )
            choices.append(
                {
                    "choice": choice,
                    "subject": thread["subject"],
                    "from": thread["headers"].get("from", ""),
                    "to": thread["headers"].get("to", ""),
                    "cc": thread["headers"].get("cc", ""),
                }
            )
    lines = [f"Gmail: {sender} · Tháng {report_date:%m/%Y}"]
    lines.extend(
        f"{item['subject']}\nTừ: {item['from']}\nTo: {item['to']}\nCC: {item['cc']}\nChọn: chọn luồng mail {item['choice']}"
        for item in choices
    )
    if not choices:
        lines.append("Không tìm thấy luồng báo cáo đúng tháng trong tài khoản này.")
    return {
        "ok": True,
        "message": "\n\n".join(lines),
        "data": {"sender": sender, "choices": choices},
    }


def select_choice(db, directory, owner, choice):
    from . import mail_report as mail

    if not isinstance(choice, str) or not re.fullmatch(r"[a-f0-9]{16}", choice):
        raise MailReportError("Mã lựa chọn không hợp lệ. Tìm luồng mail lại.")
    config = mail._configuration(directory)
    if config.get("sender_policy") != "account":
        raise MailReportError("Kết nối lại Gmail để chọn luồng theo tài khoản.")
    sender = config["sender"].casefold()
    with closing(sqlite3.connect(db)) as cx, cx:
        _initialize(cx)
        row = cx.execute(
            "SELECT month,thread_id FROM email_thread_offers WHERE choice=? AND owner=? AND sender=? AND expires>?",
            (choice, owner, sender, time.time()),
        ).fetchone()
        if not row:
            raise MailReportError("Lựa chọn hết hạn hoặc thuộc tài khoản khác. Tìm luồng mail lại.")
        cx.execute(
            "INSERT INTO email_thread_selection VALUES(?,?,?) ON CONFLICT(sender,month) DO UPDATE SET thread_id=excluded.thread_id",
            (sender, *row),
        )
        cx.execute("DELETE FROM email_thread_offers WHERE owner=? AND sender=?", (owner, sender))
    return {
        "ok": True,
        "message": f"Đã chọn luồng tháng {row[0]} cho {sender}. Chưa gửi thư. Tạo phiếu hoặc xác nhận lại phiếu đang chờ để xem To/CC cập nhật.",
    }
