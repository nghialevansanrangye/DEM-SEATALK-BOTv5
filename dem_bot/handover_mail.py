"""Explicitly confirmed Reply all of a prepared SPX reconciliation."""

import base64
import hashlib
import json
import sqlite3
import re
from contextlib import closing
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

from . import mail_report as mail
from .handover_draft import serialized


def pending_path(data_dir, owner):
    return (
        Path(data_dir)
        / "handover"
        / ("pending-" + hashlib.sha256(owner.encode()).hexdigest() + ".json")
    )


def authorize_actor(data_dir, owner, actor):
    if not isinstance(actor, str) or not re.fullmatch(r"[a-f0-9]{64}", actor):
        raise mail.MailReportError("Không xác định được người đối soát SPX.")
    path = pending_path(data_dir, owner)
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise mail.MailReportError("Không còn báo cáo SPX chờ xác nhận.") from None
    report["authorized_actor"] = actor
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def actor_can_confirm(data_dir, owner, actor):
    if not isinstance(actor, str) or not re.fullmatch(r"[a-f0-9]{64}", actor):
        return False
    try:
        report = json.loads(pending_path(data_dir, owner).read_text(encoding="utf-8"))
        return report.get("authorized_actor") == actor
    except (OSError, ValueError):
        return False


@serialized
def prepare(data_dir, owner, result):
    path = Path(result["report_path"])
    saved = dict(
        result,
        sender=mail._configuration(data_dir)["sender"],
        report_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    pending = pending_path(data_dir, owner)
    pending.parent.mkdir(parents=True, exist_ok=True)
    try:
        previous = json.loads(pending.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    temporary = pending.with_suffix(".tmp")
    temporary.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    temporary.replace(pending)
    remove_old_attachment(data_dir, previous, keep=path)


def remove_old_attachment(data_dir, report, keep=None):
    """Remove only a superseded pending workbook inside the SPX report directory."""
    if not isinstance(report, dict) or not report.get("report_path"):
        return
    path = Path(report["report_path"]).resolve()
    root = (Path(data_dir) / "handover").resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != ".xlsx":
        return
    if keep is not None and path == Path(keep).resolve():
        return
    # Another owner may still be waiting to send this same attachment.
    for pending in root.glob("pending-*.json"):
        try:
            other = json.loads(pending.read_text(encoding="utf-8"))
            if Path(other["report_path"]).resolve() == path:
                return
        except (OSError, ValueError, KeyError, TypeError):
            return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass  # A workbook open in Excel must not invalidate the newly prepared report.


def build_message(report, sender, attachment):
    sources = report["sources"]
    threads = {s.get("thread_id") for s in sources}
    if len(threads) != 1 or not next(iter(threads)):
        raise mail.MailReportError(
            "Báo cáo gồm nhiều luồng mail; chưa chọn được luồng Reply all. Không gửi."
        )
    source = sources[0]
    headers = source["headers"]
    message_id = headers.get("message-id", "")
    if not message_id or "\n" in message_id or "\r" in message_id:
        raise mail.MailReportError("Thư bàn giao thiếu Message-ID hợp lệ; chưa gửi.")
    to, cc = mail._reply_all_addresses(headers, sender, [])
    if not to and not cc:
        raise mail.MailReportError("Không có người nhận để Reply all.")
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    subject = headers["subject"]
    message["Subject"] = subject if subject.lower().startswith("re:") else "Re: " + subject
    message["In-Reply-To"] = message_id
    message["References"] = (headers.get("references", "") + " " + message_id).strip()
    message["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[1])
    message.set_content(report["email_body"])
    message.add_attachment(
        attachment,
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=Path(report["report_path"]).name,
    )
    return message, source["thread_id"]


@serialized
def confirm(data_dir, owner):
    try:
        report = json.loads(pending_path(data_dir, owner).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise mail.MailReportError(
            "Chưa có báo cáo SPX chờ gửi. Chạy đối soát SPX trước."
        ) from None
    if report.get("refresh_requires_update"):
        raise mail.MailReportError(
            "Đã tra lại trạng thái; bấm Cập nhật để đồng bộ nội dung mail và file trước khi gửi."
        )
    config = mail._configuration(data_dir)
    sender = config["sender"]
    if report.get("sender") != sender:
        raise mail.MailReportError("Tài khoản Gmail đã đổi; đối soát lại trước khi gửi.")
    path = Path(report["report_path"]).resolve()
    root = (Path(data_dir) / "handover").resolve()
    if not path.is_relative_to(root):
        raise mail.MailReportError("Đường dẫn báo cáo không hợp lệ.")
    attachment = path.read_bytes()
    if (
        not attachment
        or len(attachment) > mail.MAX_WORKBOOK_BYTES
        or hashlib.sha256(attachment).hexdigest() != report["report_sha256"]
    ):
        raise mail.MailReportError(
            "File Excel đã thay đổi; đối soát lại để xem đúng bản trước khi gửi."
        )
    message, thread = build_message(report, sender, attachment)
    token = mail.gmail_token_path(data_dir, sender, config["sender"])
    with mail._authorized_session(token, mail.GMAIL_AUTH_SCOPES) as session:
        from .handover import gmail_get

        if gmail_get(session, "profile").get("emailAddress", "").casefold() != sender.casefold():
            raise mail.MailReportError("Tài khoản Gmail không khớp; chưa gửi.")
        # Durable reservation: a crash or ambiguous network failure cannot cause a resend.
        db = root / "delivery.sqlite3"
        with closing(sqlite3.connect(db)) as cx, cx:
            cx.execute(
                "CREATE TABLE IF NOT EXISTS delivery (sender TEXT, day TEXT, thread TEXT, state TEXT, message_id TEXT, PRIMARY KEY(sender,day,thread))"
            )
            try:
                cx.execute(
                    "INSERT INTO delivery VALUES (?,?,?,?,?)",
                    (sender.casefold(), report["date"], thread, "sending", message["Message-ID"]),
                )
            except sqlite3.IntegrityError:
                raise mail.MailReportError(
                    "Báo cáo ngày này đã gửi hoặc lượt gửi trước chưa rõ kết quả. Kiểm tra Gmail; bot không gửi trùng."
                ) from None
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        try:
            response = session.post(
                "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                json={"raw": raw, "threadId": thread},
                timeout=30,
            )
            response.raise_for_status()
            result = response.json()
            if not result.get("id") or result.get("threadId") != thread:
                raise ValueError("Unconfirmed delivery")
        except Exception:
            raise mail.MailReportError(
                "Chưa xác nhận được Gmail đã gửi. Kiểm tra Gmail; bot không tự gửi lại để tránh trùng."
            ) from None
        with closing(sqlite3.connect(db)) as cx, cx:
            cx.execute(
                "UPDATE delivery SET state=? WHERE sender=? AND day=? AND thread=?",
                ("sent", sender.casefold(), report["date"], thread),
            )
    return {
        "ok": True,
        "command": "handover.confirm",
        "message": "Đã Reply all mail SPX ngày " + report["date"] + ", kèm file Excel đối soát.",
    }
