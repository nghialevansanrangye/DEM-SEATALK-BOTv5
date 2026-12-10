"""Prepare a filled warehouse handoff workbook and send it through Gmail."""

from email.message import EmailMessage
from email import message_from_bytes, policy
from email.utils import getaddresses, make_msgid
import base64
import hashlib
import json
from contextlib import closing
import os
import re
import sqlite3
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
import unicodedata
from urllib.parse import quote
from xml.etree import ElementTree as ET  # noqa: F401 - compatibility export

from .mail_types import (
    MailReportError as MailReportError,
    MailDeliveryUncertain as MailDeliveryUncertain,
    MailPreviewChanged,
)
from .mail_workbook import (
    _normalize_tracking_code as _normalize_tracking_code,
    _parse_order_total as _parse_order_total,
    _compact_entries as _compact_entries,
    _column_index as _column_index,
    _shared_strings as _shared_strings,
    _cell_text as _cell_text,
    _cells_by_column as _cells_by_column,
    _set_cell as _set_cell,
    _update_cached_formula as _update_cached_formula,
    _update_template_date as _update_template_date,
    _fill_workbook as _fill_workbook,
)

from .sheet_source import SCOPES as SHEET_SCOPES

GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_METADATA_SCOPE = "https://www.googleapis.com/auth/gmail.metadata"
GMAIL_MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
IDENTITY_SCOPES = ("openid", "https://www.googleapis.com/auth/userinfo.email")
GMAIL_AUTH_SCOPES = (GMAIL_SCOPE, GMAIL_METADATA_SCOPE, GMAIL_MODIFY_SCOPE, *IDENTITY_SCOPES)
MAX_CONFIG_BYTES = 1024 * 1024
MAX_WORKBOOK_BYTES = 20 * 1024 * 1024
MAX_ROWS = 10000
MAX_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
MAX_LABEL_THREAD_PAGES = 10
_report_files_lock = threading.RLock()
M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def _email(value):
    return (
        isinstance(value, str)
        and len(value) <= 254
        and re.fullmatch(
            r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", value
        )
        is not None
    )


def gmail_token_path(data_dir, sender, primary_sender=None):
    digest = hashlib.sha256(sender.casefold().encode("utf-8")).hexdigest()
    token = Path(data_dir) / f"gmail-token-{digest}.json"
    if token.is_file():
        return token
    legacy = Path(data_dir) / "gmail-token.json"
    return legacy if sender.casefold() == (primary_sender or "").casefold() else token


def _account_sender(config):
    return (
        config.get(
            "sender_policy", "account" if len(config["senders"]) == 1 else "monthly_rotation"
        )
        == "account"
    )


def _sender_token(data_dir, config):
    if config.get("sender_policy") == "account":
        from .mail_accounts import account_file

        return account_file(data_dir, config["sender"])
    return gmail_token_path(
        data_dir, config["sender"], config.get("primary_sender", config["sender"])
    )


def _configuration(data_dir):
    path = Path(data_dir) / "email-report.json"
    try:
        body = path.read_bytes()
        if len(body) > MAX_CONFIG_BYTES:
            raise ValueError()
        config = json.loads(body)
    except (OSError, ValueError):
        raise MailReportError(
            "Chưa cấu hình phiếu Excel/email. Chạy CAU_HINH_GUI_MAIL.bat."
        ) from None
    if not isinstance(config, dict):
        raise MailReportError("Cấu hình phiếu Excel/email không hợp lệ.")
    senders = config.get("senders", [config.get("sender")])
    gmail_label = config.get("gmail_label", "WH")
    if (
        not isinstance(config.get("spreadsheet_id"), str)
        or re.fullmatch(r"[A-Za-z0-9_-]{20,128}", config["spreadsheet_id"]) is None
        or not isinstance(config.get("sheet_gid"), str)
        or re.fullmatch(r"\d{1,20}", config["sheet_gid"]) is None
        or not _email(config.get("sender"))
        or not isinstance(senders, list)
        or not senders
        or any(not _email(sender) for sender in senders)
        or config["sender"].casefold() not in {sender.casefold() for sender in senders}
        or len({sender.casefold() for sender in senders}) != len(senders)
        or not isinstance(gmail_label, str)
        or not gmail_label.strip()
        or len(gmail_label) > 225
        or any(ord(char) < 32 or ord(char) == 127 for char in gmail_label)
        or not isinstance(config.get("recipients"), list)
        or any(not _email(recipient) for recipient in config["recipients"])
        or not isinstance(config.get("excluded_recipients", []), list)
        or any(not _email(value) for value in config.get("excluded_recipients", []))
        or len({recipient.casefold() for recipient in config["recipients"]})
        != len(config["recipients"])
        or not isinstance(config.get("subject"), str)
        or not config["subject"].strip()
        or len(config["subject"]) > 200
        or any(ord(char) < 32 or ord(char) == 127 for char in config["subject"])
        or not isinstance(config.get("template_path"), str)
        or not config["template_path"]
        or config.get("sender_policy", "account") not in ("account", "monthly_rotation")
    ):
        raise MailReportError("Cấu hình phiếu Excel/email thiếu hoặc sai thông tin.")
    try:
        template = Path(config["template_path"]).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        raise MailReportError("Không tìm thấy file mẫu Excel đã cấu hình.") from None
    if not template.is_file() or template.suffix.lower() != ".xlsx":
        raise MailReportError("File mẫu phải là workbook .xlsx.")
    try:
        template_size = template.stat().st_size
    except OSError:
        raise MailReportError("Không đọc được thông tin file mẫu Excel.") from None
    if template_size > MAX_WORKBOOK_BYTES:
        raise MailReportError("File mẫu Excel vượt giới hạn 20 MB.")
    return {
        **config,
        "gmail_label": gmail_label.strip(),
        "senders": senders,
        "template_path": template,
    }


def get_recipients(data_dir):
    config = _configuration(data_dir)
    return {
        "ok": True,
        "data": {
            "sender": config["sender"],
            "senders": config["senders"],
            "recipients": config["recipients"],
        },
    }


def save_recipients(data_dir, recipients):
    if not isinstance(recipients, list):
        raise MailReportError("Danh sách người nhận không hợp lệ.")
    normalized = [value.strip() if isinstance(value, str) else value for value in recipients]
    if any(not _email(value) for value in normalized):
        raise MailReportError("Có địa chỉ email người nhận không hợp lệ.")
    if len({value.casefold() for value in normalized}) != len(normalized):
        raise MailReportError("Danh sách email nhận có địa chỉ bị lặp.")
    config = _configuration(data_dir)
    path = Path(data_dir) / "email-report.json"
    kept = {value.casefold() for value in normalized}
    excluded = sorted(
        {value.casefold() for value in config.get("excluded_recipients", [])}
        | {value.casefold() for value in config["recipients"] if value.casefold() not in kept}
    )
    excluded = [value for value in excluded if value not in kept]
    descriptor, temporary = tempfile.mkstemp(prefix=".email-recipients-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(
                {
                    **config,
                    "template_path": str(config["template_path"]),
                    "recipients": normalized,
                    "excluded_recipients": excluded,
                },
                stream,
                ensure_ascii=False,
                indent=2,
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError:
        raise MailReportError("Không lưu được danh sách email người nhận.") from None
    finally:
        Path(temporary).unlink(missing_ok=True)
    return {
        "ok": True,
        "message": f"Đã lưu {len(normalized)} địa chỉ nhận email.",
        "data": {"recipients": normalized},
    }


def _authorized_session(token_path, scopes):
    if GMAIL_MODIFY_SCOPE in scopes:
        try:
            saved = json.loads(Path(token_path).read_text(encoding="utf-8"))
            granted = saved.get("granted_scopes") or saved.get("scopes") or []
            if isinstance(granted, str):
                granted = granted.split()
        except (OSError, ValueError, AttributeError):
            granted = []
        if not isinstance(granted, list) or not any(
            scope in granted for scope in (GMAIL_MODIFY_SCOPE, "https://mail.google.com/")
        ):
            raise MailReportError(
                "Gmail chưa cấp quyền gắn nhãn WH. Chạy CAU_HINH_GUI_MAIL.bat, "
                "nhập lại danh sách tài khoản gửi và cấp thêm quyền Gmail."
            )
    try:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials

        credentials = Credentials.from_authorized_user_file(str(token_path), scopes=scopes)
        return AuthorizedSession(credentials)
    except Exception:
        raise MailReportError(
            "Không đọc được quyền Google đã lưu. Chạy lại cấu hình Google."
        ) from None


def _response_json(response):
    try:
        response.raise_for_status()
        result = response.json()
    except Exception as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        detail = f" HTTP {status}." if type(status) is int and 100 <= status <= 599 else ""
        raise MailReportError(
            "Google không cho phép đọc Sheet hoặc mạng đang lỗi." + detail
        ) from None
    if not isinstance(result, dict):
        raise MailReportError("Google Sheets trả dữ liệu không hợp lệ.")
    return result


def _read_source(data_dir, config):
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + config["spreadsheet_id"]
    with _authorized_session(Path(data_dir) / "google-sheet-token.json", SHEET_SCOPES) as session:
        try:
            metadata = _response_json(
                session.get(base, params={"fields": "sheets.properties"}, timeout=30)
            )
            sheets = [
                item["properties"]
                for item in metadata.get("sheets", [])
                if isinstance(item, dict) and isinstance(item.get("properties"), dict)
            ]
            sheet = next(
                (item for item in sheets if str(item.get("sheetId")) == config["sheet_gid"]),
                None,
            )
            if sheet is None or not isinstance(sheet.get("title"), str):
                raise MailReportError("Không tìm thấy tab Google Sheets theo gid đã cấu hình.")
            title = sheet["title"].replace("'", "''")
            value_range = quote(f"'{title}'!F15:Q", safe="")
            result = _response_json(
                session.get(
                    base + "/values/" + value_range,
                    params={"valueRenderOption": "FORMATTED_VALUE", "majorDimension": "ROWS"},
                    timeout=30,
                )
            )
        except MailReportError:
            raise
        except Exception:
            raise MailReportError("Không tải được dữ liệu Google Sheets.") from None
    values = result.get("values", [])
    if not isinstance(values, list) or len(values) > MAX_ROWS + 1:
        raise MailReportError("Dữ liệu Google Sheets vượt giới hạn hoặc không hợp lệ.")
    if not values or not isinstance(values[0], list) or len(values[0]) <= 11:
        raise MailReportError("Không đọc được tổng số đơn tại ô Q15 trong Google Sheets.")
    _parse_order_total(values[0][11])
    entries = []
    for row_number, row in enumerate(values[1:], start=16):
        if not isinstance(row, list):
            raise MailReportError("Có dòng Google Sheets không hợp lệ.")
        vndb = row[0] if len(row) > 0 else ""
        vndl = row[4] if len(row) > 4 else ""
        if not isinstance(vndb, (str, int, float)) or not isinstance(vndl, (str, int, float)):
            raise MailReportError("Mã kho trong Google Sheets phải là giá trị dạng chữ hoặc số.")
        vndb = _normalize_tracking_code(vndb, "F", row_number)
        vndl = _normalize_tracking_code(vndl, "J", row_number)
        if vndb or vndl:
            entries.append((vndb, vndl))
    if not entries:
        raise MailReportError("Google Sheets không có mã VNDB/VNDL để điền.")
    entries = _compact_entries(entries)
    return entries, sum(bool(code) for pair in entries for code in pair)


def _initialize(cx):
    cx.execute("""CREATE TABLE IF NOT EXISTS email_delivery_history (
        id INTEGER PRIMARY KEY,
        sender TEXT NOT NULL, report_path TEXT NOT NULL, report_date TEXT NOT NULL,
        state TEXT NOT NULL, thread_id TEXT NOT NULL DEFAULT '',
        detail TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL)""")
    cx.execute("""CREATE TABLE IF NOT EXISTS pending_email_reports (
            owner TEXT PRIMARY KEY, report_path TEXT NOT NULL, created_at REAL NOT NULL,
            state TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
            sender TEXT NOT NULL, recipients TEXT NOT NULL, subject TEXT NOT NULL,
            authorized_actor TEXT NOT NULL DEFAULT 'desktop',
            report_date TEXT NOT NULL DEFAULT '')""")
    cx.execute("""CREATE TABLE IF NOT EXISTS email_sender_rotation (
               id INTEGER PRIMARY KEY CHECK(id=1), next_index INTEGER NOT NULL)""")
    columns = {row[1] for row in cx.execute("PRAGMA table_info(pending_email_reports)")}
    if "authorized_actor" not in columns:
        cx.execute(
            "ALTER TABLE pending_email_reports "
            "ADD COLUMN authorized_actor TEXT NOT NULL DEFAULT 'desktop'"
        )
    if "total_orders" not in columns:
        cx.execute("ALTER TABLE pending_email_reports ADD COLUMN total_orders INTEGER")
    if "report_date" not in columns:
        cx.execute(
            "ALTER TABLE pending_email_reports ADD COLUMN report_date TEXT NOT NULL DEFAULT ''"
        )
    if "mail_preview" not in columns:
        cx.execute(
            "ALTER TABLE pending_email_reports ADD COLUMN mail_preview TEXT NOT NULL DEFAULT ''"
        )
    thread_table = cx.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='email_month_threads'"
    ).fetchone()
    if thread_table:
        thread_columns = {row[1] for row in cx.execute("PRAGMA table_info(email_month_threads)")}
        if "sender" not in thread_columns:
            cx.execute("ALTER TABLE email_month_threads RENAME TO email_month_threads_legacy")
            cx.execute("""CREATE TABLE email_month_threads (
                       sender TEXT NOT NULL, month TEXT NOT NULL,
                       thread_id TEXT NOT NULL, message_id TEXT NOT NULL,
                       references_header TEXT NOT NULL DEFAULT '',
                       state TEXT NOT NULL DEFAULT 'ready', updated_at REAL NOT NULL,
                       PRIMARY KEY(sender,month))""")
            cx.execute("""INSERT INTO email_month_threads
                   (sender,month,thread_id,message_id,references_header,state,updated_at)
                   SELECT '',month,thread_id,message_id,references_header,state,updated_at
                   FROM email_month_threads_legacy""")
            cx.execute("DROP TABLE email_month_threads_legacy")
    else:
        cx.execute("""CREATE TABLE email_month_threads (
                   sender TEXT NOT NULL, month TEXT NOT NULL,
                   thread_id TEXT NOT NULL, message_id TEXT NOT NULL,
                   references_header TEXT NOT NULL DEFAULT '',
                   state TEXT NOT NULL DEFAULT 'ready', updated_at REAL NOT NULL,
                   PRIMARY KEY(sender,month))""")


def _month_subject(report_date):
    return (
        "Team FD gửi xác nhận danh sách đơn hàng Cancel after checking từ OB tháng "
        + report_date.strftime("%m.%Y")
    )


def _today():
    return datetime.now().date()


def _report_date(report_date, report_path, created_at):
    if isinstance(report_date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", report_date):
        try:
            return datetime.strptime(report_date, "%Y-%m-%d").date()
        except ValueError:
            pass
    match = re.fullmatch(
        r"BBBG -WH ngày (\d{2})-(\d{2})-(\d{4})(?: \(\d+\))?",
        Path(report_path).stem,
    )
    if match:
        try:
            return datetime.strptime("".join(match.groups()), "%d%m%Y").date()
        except ValueError:
            pass
    return datetime.fromtimestamp(created_at).date()


def authorize_seatalk_sender(db, owner, actor):
    if not isinstance(actor, str) or re.fullmatch(r"[a-f0-9]{64}", actor) is None:
        raise MailReportError("Không xác định được người yêu cầu gửi email SeaTalk.")
    with closing(sqlite3.connect(db)) as cx, cx:
        _initialize(cx)
        changed = cx.execute(
            """UPDATE pending_email_reports SET authorized_actor=?
               WHERE owner=? AND state='pending'""",
            (actor, owner),
        )
        if changed.rowcount != 1:
            raise MailReportError("Không còn email SeaTalk chờ xác nhận.")


def seatalk_sender_can_confirm(db, owner, actor):
    if not isinstance(actor, str) or re.fullmatch(r"[a-f0-9]{64}", actor) is None:
        return False
    with closing(sqlite3.connect(db)) as cx, cx:
        _initialize(cx)
        row = cx.execute(
            """SELECT 1 FROM pending_email_reports
               WHERE owner=? AND state='pending' AND authorized_actor=?""",
            (owner, actor),
        ).fetchone()
        return row is not None


def prepare(db, data_dir, owner):
    config = _configuration(data_dir)
    from .mail_threads import preferences

    config["preferred_threads"] = preferences(db, config["sender"])
    entries, total_orders = _read_source(data_dir, config)
    if not entries:
        raise MailReportError("Google Sheets không có mã VNDB/VNDL để điền.")
    try:
        template_bytes = config["template_path"].read_bytes()
    except OSError:
        raise MailReportError("Không đọc được file mẫu Excel.") from None
    report_date = _today()
    preview = (
        _prepare_mail_preview(data_dir, config, report_date)
        if config.get("sender_policy") == "account"
        else None
    )
    workbook, total, vndb_count, vndl_count = _fill_workbook(template_bytes, entries, report_date)
    total_orders = vndb_count + vndl_count
    if len(workbook) > MAX_WORKBOOK_BYTES:
        raise MailReportError("File Excel đã tạo vượt giới hạn 20 MB.")
    with _report_files_lock:
        output_dir = Path(data_dir) / "email-reports"
        output_dir.mkdir(parents=True, exist_ok=True)
        filename = "BBBG -WH ngày " + report_date.strftime("%d-%m-%Y")
        suffix = 1
        while True:
            collision_suffix = "" if suffix == 1 else f" ({suffix})"
            output_path = output_dir / f"{filename}{collision_suffix}.xlsx"
            try:
                with output_path.open("xb") as stream:
                    stream.write(workbook)
                break
            except FileExistsError:
                suffix += 1
            except OSError:
                raise MailReportError("Không lưu được bản sao Excel trong thư mục data.") from None
        subject = _month_subject(report_date)
        report_date_text = report_date.isoformat()
        with closing(sqlite3.connect(db)) as cx, cx:
            _initialize(cx)
            cx.execute("BEGIN IMMEDIATE")
            current = cx.execute(
                "SELECT state FROM pending_email_reports WHERE owner=?", (owner,)
            ).fetchone()
            if current and current[0] == "sending":
                output_path.unlink(missing_ok=True)
                raise MailReportError(
                    "Bot đang gửi phiếu hiện tại. Chờ có kết quả gửi rồi hãy tạo phiếu mới."
                )
            replaced_pending = bool(current and current[0] == "pending")
            cx.execute(
                """INSERT INTO pending_email_reports
                   (owner,report_path,created_at,state,detail,sender,recipients,subject,total_orders,
                    report_date,mail_preview)
                   VALUES(?,?,?,'pending','',?,?,?,?,?,?) ON CONFLICT(owner) DO UPDATE SET
                   report_path=excluded.report_path,created_at=excluded.created_at,
                   state='pending',detail='',sender=excluded.sender,
                   recipients=excluded.recipients,subject=excluded.subject,
                   total_orders=excluded.total_orders,
                   report_date=excluded.report_date,
                   mail_preview=excluded.mail_preview,
                   authorized_actor='desktop'""",
                (
                    owner,
                    str(output_path),
                    time.time(),
                    config["sender"],
                    json.dumps(config["recipients"], ensure_ascii=False),
                    subject,
                    total_orders,
                    report_date_text,
                    json.dumps(preview, ensure_ascii=False) if preview is not None else "",
                ),
            )
    return {
        "ok": True,
        "command": "email.prepare",
        "message": (
            (
                "Đã tạo lại phiếu Excel từ Google Sheets: "
                if replaced_pending
                else "Đã tạo bản sao phiếu Excel từ Google Sheets: "
            )
            + output_path.name
            + (
                ". Phiếu mới thay phiếu đang chờ; xác nhận sẽ gửi bản mới nhất"
                if replaced_pending
                else ""
            )
            + f". VNDB: {vndb_count} mã; VNDL: {vndl_count} mã. "
            + f"Tổng số đơn: {total_orders}. "
            + (
                "Email gửi: " + config["sender"]
                if _account_sender(config)
                else "Tài khoản gửi luân phiên theo tháng: " + ", ".join(config["senders"])
            )
            + ". "
            + "Bot sẽ Reply all vào luồng tháng "
            + report_date.strftime("%m/%Y")
            + " trong nhãn Gmail "
            + config["gmail_label"]
            + "; nếu chưa có sẽ tạo luồng mới với To/CC từ tháng trước. Không tìm thấy luồng mẫu thì không gửi"
            + ". Kiểm tra xong, gửi `xác nhận gửi mail` để gửi."
            + ("\n" + _preview_message(preview) if preview else "")
        ),
        "data": {
            "filename": output_path.name,
            "recipient": "To/CC từ luồng mail",
            "subject": subject,
            "report_date": report_date.strftime("%d/%m/%Y"),
            "rows": total,
            "vndb": vndb_count,
            "vndl": vndl_count,
            "total_orders": total_orders,
            "confirmation_required": True,
            "replaced_pending": replaced_pending,
            "sender": config["sender"],
            "mail_preview": preview,
        },
    }


def _gmail_message_ids(response):
    try:
        result = response.json()
    except (AttributeError, ValueError):
        result = None
    if not isinstance(result, dict):
        raise MailDeliveryUncertain(
            "Gmail đã nhận yêu cầu nhưng không trả mã thư/luồng; " "không gửi lại để tránh trùng."
        )
    thread_id, gmail_message_id = result.get("threadId"), result.get("id")
    if (
        not isinstance(thread_id, str)
        or not thread_id
        or not isinstance(gmail_message_id, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,256}", gmail_message_id) is None
    ):
        raise MailDeliveryUncertain(
            "Gmail đã nhận thư nhưng thiếu mã thư hoặc mã luồng; "
            "không gửi lại để tránh tạo thư trùng."
        )
    return thread_id, gmail_message_id


def _gmail_metadata_get(session, endpoint, params, label):
    try:
        response = session.get(
            "https://gmail.googleapis.com/gmail/v1/users/me/" + endpoint,
            params=params,
            timeout=30,
        )
        response.raise_for_status()
        result = response.json()
    except Exception:
        raise MailReportError(
            f"Không đọc được metadata Gmail {label}. Kiểm tra tài khoản và quyền gmail.metadata."
        ) from None
    if not isinstance(result, dict):
        raise MailReportError(f"Gmail trả dữ liệu metadata không hợp lệ khi đọc {label}.")
    return result


def _is_delivery_notification(message):
    """Delivery reports are not a conversation reply or a Reply-all target."""
    payload = message.get("payload")
    if not isinstance(payload, dict):
        return False
    headers = {
        item["name"].casefold(): item["value"]
        for item in payload.get("headers", [])
        if isinstance(item, dict)
        and isinstance(item.get("name"), str)
        and isinstance(item.get("value"), str)
    }
    senders = getaddresses([headers.get("from", "")])
    if any(
        address.casefold().split("@", 1)[0] in ("mailer-daemon", "postmaster")
        for _, address in senders
    ):
        return True
    content_type = headers.get("content-type", "").casefold()
    return (
        "multipart/report" in content_type and "delivery-status" in content_type
    ) or payload.get("mimeType", "").casefold() == "message/delivery-status"


def _latest_thread_message(session, thread_id):
    thread = _gmail_metadata_get(
        session,
        "threads/" + quote(thread_id, safe=""),
        {
            "format": "metadata",
            "metadataHeaders": [
                "Subject",
                "Message-ID",
                "References",
                "Reply-To",
                "From",
                "To",
                "Cc",
                "Content-Type",
            ],
            "fields": "id,messages(id,threadId,internalDate,labelIds,payload(mimeType,headers(name,value)))",
        },
        "luồng email",
    )
    messages = thread.get("messages")
    if thread.get("id") != thread_id or not isinstance(messages, list) or not messages:
        raise MailReportError("Không lấy được thư mới nhất trong luồng Gmail đã chọn.")
    latest = None
    delivery_reports = []
    latest_timestamp = -1
    for message in messages:
        if not isinstance(message, dict):
            continue
        if any(label in message.get("labelIds", []) for label in ("DRAFT", "TRASH", "SPAM")):
            continue
        if _is_delivery_notification(message):
            if isinstance(message.get("id"), str):
                delivery_reports.append(message["id"])
            continue
        try:
            timestamp = int(message.get("internalDate", "0"))
        except (TypeError, ValueError):
            raise MailReportError(
                "Gmail không trả thời gian hợp lệ để chọn thư mới nhất."
            ) from None
        if timestamp > latest_timestamp:
            latest, latest_timestamp = message, timestamp
    if latest is None:
        return None
    payload = latest.get("payload")
    headers = payload.get("headers") if isinstance(payload, dict) else None
    if not isinstance(headers, list):
        raise MailReportError("Gmail không trả header metadata của luồng email.")
    values = {}
    for header in headers:
        if (
            isinstance(header, dict)
            and isinstance(header.get("name"), str)
            and isinstance(header.get("value"), str)
        ):
            values[header["name"].casefold()] = header["value"]
    subject = values.get("subject")
    if not isinstance(subject, str) or not subject.strip() or "\r" in subject or "\n" in subject:
        raise MailReportError("Thư mới nhất trong Gmail không có tiêu đề hợp lệ.")
    message_id = values.get("message-id")
    if not isinstance(message_id, str) or re.fullmatch(r"<[^<>\s]+@[^<>\s]+>", message_id) is None:
        raise MailReportError("Thư trong luồng Gmail không có Message-ID hợp lệ.")
    references = values.get("references", "").strip()
    return {
        "thread_id": thread_id,
        "message_id": message_id,
        "references_header": (references + " " if references else "") + message_id,
        "headers": values,
        "internal_date": latest_timestamp,
        "subject": subject,
        "delivery_reports": delivery_reports,
    }


def _nonexistent_recipients(raw):
    """Only structured permanent bad-mailbox/domain DSNs justify exclusion."""
    message = message_from_bytes(raw, policy=policy.default)
    failed = set()
    if message.get_content_type() != "multipart/report":
        return failed
    for part in message.iter_parts():
        if part.get_content_type() != "message/delivery-status":
            continue
        blocks = part.get_payload()
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if str(block.get("Action", "")).strip().casefold() != "failed":
                continue
            status = str(block.get("Status", "")).strip()
            diagnostic = str(block.get("Diagnostic-Code", "")).casefold()
            inactive = status == "5.2.1" and any(
                text in diagnostic
                for text in (
                    "email account that you tried to reach is inactive",
                    "mailbox is disabled",
                    "account is disabled",
                )
            )
            if status not in ("5.1.1", "5.1.2") and not inactive:
                continue
            recipient = str(block.get("Final-Recipient", ""))
            kind, separator, address = recipient.partition(";")
            address = address.strip().casefold()
            if separator and kind.strip().casefold() == "rfc822" and _email(address):
                failed.add(address)
    return failed


def _failed_thread_recipients(session, thread):
    failed = set()
    for message_id in set(thread.get("delivery_reports", [])):
        result = _gmail_metadata_get(
            session,
            "messages/" + quote(message_id, safe=""),
            {"format": "raw", "fields": "raw"},
            "thông báo trả thư",
        )
        raw = result.get("raw")
        if not isinstance(raw, str):
            raise MailReportError("Không đọc được thông báo trả thư để lọc người nhận.")
        try:
            failed.update(
                _nonexistent_recipients(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
            )
        except (ValueError, TypeError):
            raise MailReportError("Thông báo trả thư Gmail không hợp lệ.") from None
    return failed


def _gmail_label_id(session, label_name, create=False):
    labels = _gmail_metadata_get(
        session,
        "labels",
        {"fields": "labels(id,name)"},
        f"label {label_name}",
    ).get("labels")
    label_id = next(
        (
            item["id"]
            for item in labels or []
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and isinstance(item.get("name"), str)
            and item["name"].casefold() == label_name.casefold()
        ),
        None,
    )
    if label_id is None:
        if not create:
            raise MailReportError(f"Không tìm thấy Gmail label “{label_name}”.")
        try:
            response = session.post(
                "https://gmail.googleapis.com/gmail/v1/users/me/labels",
                json={
                    "name": label_name,
                    "labelListVisibility": "labelShow",
                    "messageListVisibility": "show",
                },
                timeout=30,
            )
            response.raise_for_status()
            created = response.json()
            label_id = created.get("id") if isinstance(created, dict) else None
            if not isinstance(label_id, str) or not label_id:
                raise ValueError()
        except Exception:
            raise MailReportError(
                f"Không tạo được Gmail label “{label_name}”. "
                "Kiểm tra quyền Gmail hoặc chạy CAU_HINH_GUI_MAIL.bat."
            ) from None
    return label_id


def _subject_month(subject):
    normalized = "".join(
        char
        for char in unicodedata.normalize("NFKD", subject.casefold())
        if not unicodedata.combining(char)
    )
    matches = re.findall(
        r"\b(?:thang|month)\s+(0?[1-9]|1[0-2])\s*[./-]\s*([0-9]{4})(?![0-9])",
        normalized,
    )
    if len(matches) != 1:
        return None
    month, year = matches[0]
    return f"{year}-{int(month):02d}"


def _find_labeled_thread(session, label_name, report_date=None, label_id=None, *, strict=False):
    label_id = label_id or _gmail_label_id(session, label_name)
    page_token = None
    latest = None
    matching = set()
    for _ in range(MAX_LABEL_THREAD_PAGES):
        params = {
            "labelIds": [label_id],
            "maxResults": 500,
            "fields": "nextPageToken,threads(id)",
        }
        if page_token:
            params["pageToken"] = page_token
        page = _gmail_metadata_get(session, "threads", params, f"label {label_name}")
        threads = page.get("threads", [])
        if not isinstance(threads, list):
            raise MailReportError("Gmail trả danh sách luồng không hợp lệ.")
        for item in threads:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            candidate = _latest_thread_message(session, item["id"])
            if (
                candidate is not None
                and report_date is not None
                and _subject_month(candidate["subject"]) != report_date.strftime("%Y-%m")
            ):
                continue
            if candidate is not None and (
                latest is None or candidate["internal_date"] > latest["internal_date"]
            ):
                latest = candidate
            if candidate is not None:
                matching.add(candidate["thread_id"])
        page_token = page.get("nextPageToken")
        if not page_token:
            break
    if page_token:
        raise MailReportError(
            f"Gmail label “{label_name}” có quá nhiều luồng để kiểm tra an toàn. "
            "Dùng label riêng cho các email báo cáo hàng tháng."
        )
    if strict and len(matching) > 1:
        raise MailReportError(
            f"Có nhiều luồng báo cáo cùng tháng trong nhãn {label_name}. "
            "Chỉ giữ nhãn này trên luồng cần gửi rồi tạo lại phiếu; chưa gửi mail."
        )
    if latest is None and report_date is None:
        raise MailReportError(f"Nhãn Gmail “{label_name}” chưa có thư để Reply all.")
    return latest


def _reply_all_addresses(headers, sender, configured_recipients):
    def addresses(header):
        return [
            address.strip()
            for _name, address in getaddresses([headers.get(header, "")])
            if _email(address.strip())
        ]

    sender_key = sender.casefold()
    to = []
    seen_to = set()
    reply_to = addresses("reply-to") or addresses("from")
    for address in reply_to + addresses("to"):
        key = address.casefold()
        if key != sender_key and key not in seen_to:
            to.append(address)
            seen_to.add(key)
    cc = []
    seen_cc = set(seen_to)
    for address in addresses("cc"):
        key = address.casefold()
        if key != sender_key and key not in seen_cc:
            cc.append(address)
            seen_cc.add(key)
    for address in configured_recipients:
        key = address.casefold()
        if key != sender_key and key not in seen_cc:
            to.append(address)
            seen_cc.add(key)
    return to, cc


def _recipient_headers(config, recipient_thread):
    """Use an explicitly restored recipient list only for its account and thread."""
    restored = config.get("restored_reply_recipients", {})
    if not isinstance(restored, dict):
        raise MailReportError("Danh sách người nhận đã khôi phục không hợp lệ.")
    entry = restored.get(recipient_thread["thread_id"])
    if entry is None:
        return recipient_thread["headers"]
    if not isinstance(entry, dict):
        raise MailReportError("Danh sách người nhận đã khôi phục không hợp lệ.")
    if str(entry.get("sender", "")).casefold() != config["sender"].casefold():
        return recipient_thread["headers"]
    for field in ("to", "cc"):
        values = entry.get(field)
        if not isinstance(values, list) or any(not _email(value) for value in values):
            raise MailReportError("Danh sách người nhận đã khôi phục không hợp lệ.")
    if not entry["to"] and not entry["cc"]:
        raise MailReportError("Danh sách người nhận đã khôi phục đang trống.")
    return {"to": ", ".join(entry["to"]), "cc": ", ".join(entry["cc"])}


def _reply_context(session, config, report_date, label_id, thread=None):
    strict = config.get("sender_policy") == "account"
    preferred = (
        config.get("preferred_threads", {}).get(report_date.strftime("%Y-%m")) if strict else None
    )
    reply = None
    if preferred:
        try:
            reply = _latest_thread_message(session, preferred["thread_id"])
        except MailReportError:
            if preferred.get("explicit"):
                raise
        if reply and _subject_month(reply["subject"]) != report_date.strftime("%Y-%m"):
            reply = None
        if reply is None and preferred.get("explicit"):
            raise MailReportError(
                "Luồng đã chọn không còn hợp lệ. Dùng tìm luồng mail để chọn lại."
            )
    if reply is None:
        reply = _find_labeled_thread(
            session, config["gmail_label"], report_date, label_id, strict=strict
        )
    if not preferred and thread is not None and thread.get("thread_id"):
        try:
            cached = _latest_thread_message(session, thread["thread_id"])
        except MailReportError:
            if reply is None:
                raise
            cached = None
        if cached is None or _subject_month(cached["subject"]) != report_date.strftime("%Y-%m"):
            if reply is None:
                raise MailReportError(
                    "Luồng Gmail đã lưu không khớp tháng của phiếu. Kiểm tra Gmail trước khi gửi."
                )
        elif strict and reply is not None and cached["thread_id"] != reply["thread_id"]:
            raise MailReportError(
                "Luồng Gmail đã lưu khác luồng đang chọn trong nhãn WH. Kiểm tra lại trước khi gửi."
            )
        elif reply is None or cached["internal_date"] > reply["internal_date"]:
            reply = cached
    if reply is None and thread is not None and thread.get("previous_state") == "uncertain":
        raise MailReportError(
            "Lượt gửi trước chưa rõ kết quả và chưa tìm thấy luồng tháng trong WH. "
            "Kiểm tra Gmail trước khi tạo thêm luồng để tránh trùng thư."
        )
    recipient_thread = reply
    if recipient_thread is None:
        from datetime import timedelta

        previous_month = report_date.replace(day=1) - timedelta(days=1)
        previous = (
            config.get("preferred_threads", {}).get(previous_month.strftime("%Y-%m"))
            if strict
            else None
        )
        if previous:
            recipient_thread = _latest_thread_message(session, previous["thread_id"])
            if recipient_thread and _subject_month(
                recipient_thread["subject"]
            ) != previous_month.strftime("%Y-%m"):
                raise MailReportError(
                    "Luồng mẫu đã chọn không đúng tháng. Tìm luồng mail để chọn lại."
                )
        else:
            recipient_thread = _find_labeled_thread(
                session, config["gmail_label"], previous_month, label_id, strict=strict
            )
    if recipient_thread is None:
        raise MailReportError(
            "Không tìm thấy luồng mail tháng hiện tại hoặc tháng trước trong nhãn "
            + config["gmail_label"]
            + " của "
            + config["sender"]
            + ". Cần có luồng mẫu với To/CC. Gắn nhãn này vào luồng báo cáo đúng trong Gmail tài khoản đó rồi tạo lại phiếu."
        )
    headers = _recipient_headers(config, recipient_thread)
    if reply is None:
        headers = {key: value for key, value in headers.items() if key.lower() in ("to", "cc")}
    to, cc = _reply_all_addresses(headers, config["sender"], [])
    excluded = {value.casefold() for value in config.get("excluded_recipients", [])}
    excluded.update(_failed_thread_recipients(session, recipient_thread))
    to = [value for value in to if value.casefold() not in excluded]
    cc = [value for value in cc if value.casefold() not in excluded]
    if not to and not cc:
        raise MailReportError("Email mới nhất không có người nhận khác để Reply all.")
    preview = {
        "sender": config["sender"].casefold(),
        "month": report_date.strftime("%Y-%m"),
        "thread_id": reply["thread_id"] if reply else "",
        "recipient_thread_id": recipient_thread["thread_id"],
        "subject": reply["subject"] if reply else _month_subject(report_date),
        "to": to,
        "cc": cc,
    }
    return reply, preview


def _check_gmail_identity(session, sender):
    profile = _response_json(
        session.get("https://openidconnect.googleapis.com/v1/userinfo", timeout=30)
    )
    if str(profile.get("email", "")).casefold() != sender.casefold():
        raise MailReportError("Tài khoản Gmail đã cấp quyền không trùng địa chỉ gửi đã cấu hình.")


def _prepare_mail_preview(data_dir, config, report_date):
    token = _sender_token(data_dir, config)
    with _authorized_session(token, GMAIL_AUTH_SCOPES) as session:
        _check_gmail_identity(session, config["sender"])
        # Preview is read-only: no labels or messages are created here.
        label_id = (
            ""
            if report_date.strftime("%Y-%m") in config.get("preferred_threads", {})
            else _gmail_label_id(session, config["gmail_label"])
        )
        _, preview = _reply_context(session, config, report_date, label_id)
        return preview


def _preview_message(preview):
    action = "Reply all" if preview["thread_id"] else "Tạo luồng tháng mới"
    return (
        f"{action}: {preview['subject']}\nTo: "
        + ", ".join(preview["to"])
        + "\nCC: "
        + ", ".join(preview["cc"])
    )


def _send_gmail(data_dir, config, report_path, subject, report_date, total_orders, thread=None):
    token = _sender_token(data_dir, config)
    delivery_started = False
    try:
        with _authorized_session(token, GMAIL_AUTH_SCOPES) as session:
            _check_gmail_identity(session, config["sender"])
            label_id = _gmail_label_id(session, config["gmail_label"], create=True)
            reply_thread, preview = _reply_context(session, config, report_date, label_id, thread)
            if config.get("sender_policy") == "account" and config.get("mail_preview") != preview:
                raise MailPreviewChanged(preview)
            attachment = report_path.read_bytes()
            if not attachment or len(attachment) > MAX_WORKBOOK_BYTES:
                raise MailReportError("File Excel đính kèm rỗng hoặc vượt giới hạn 20 MB.")
            message = EmailMessage()
            to, cc = preview["to"], preview["cc"]
            message["To"] = ", ".join(to)
            if cc:
                message["Cc"] = ", ".join(cc)
            message["From"] = config["sender"]
            message["Subject"] = (
                reply_thread["subject"] if reply_thread is not None else _month_subject(report_date)
            )
            if reply_thread is not None:
                message["In-Reply-To"] = reply_thread["message_id"]
                message["References"] = reply_thread["references_header"]
            # Supply a valid RFC Message-ID before sending. A successful Gmail POST
            # must not become an uncertain delivery because a later metadata GET fails.
            message_id = make_msgid(domain=config["sender"].rsplit("@", 1)[1])
            message["Message-ID"] = message_id
            message.set_content(
                "Team FD xác nhận số đơn hàng đã nhận bàn giao ngày "
                f"{report_date.strftime('%d/%m/%Y')}\n"
                f"Tổng số đơn đã nhận: {total_orders}\n"
                "Danh sách đơn: File đính kèm."
            )
            message.add_attachment(
                attachment,
                maintype="application",
                subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                filename=report_path.name,
            )
            raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii").rstrip("=")
            request = {"raw": raw}
            if reply_thread is not None:
                request["threadId"] = reply_thread["thread_id"]
            delivery_started = True
            response = session.post(
                "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                json=request,
                params={"fields": "id,threadId"},
                timeout=30,
            )
            response.raise_for_status()
            sent_thread_id, _gmail_message_id = _gmail_message_ids(response)
            if reply_thread is not None and sent_thread_id != reply_thread["thread_id"]:
                raise MailDeliveryUncertain(
                    "Gmail đã nhận thư nhưng trả về luồng khác; "
                    "không gửi lại để tránh tạo thư trùng."
                )
            references = (
                reply_thread["references_header"] + " " + message_id
                if reply_thread is not None
                else message_id
            )
            label_applied = True
            try:
                label_response = session.post(
                    "https://gmail.googleapis.com/gmail/v1/users/me/threads/"
                    + quote(sent_thread_id, safe="")
                    + "/modify",
                    json={"addLabelIds": [label_id]},
                    params={"fields": "id"},
                    timeout=30,
                )
                label_response.raise_for_status()
            except Exception:
                # The send is already confirmed. Preserve its IDs and never
                # turn a label-only failure into a reason to send the mail again.
                label_applied = False
            return {
                "month": report_date.strftime("%Y-%m"),
                "sender": config["sender"],
                "thread_id": sent_thread_id,
                "message_id": message_id,
                "references_header": references,
                "reply_all": reply_thread is not None,
                "subject": message["Subject"],
                "recipients": to + cc,
                "label_applied": label_applied,
            }
    except MailReportError:
        raise
    except Exception as error:
        response = getattr(error, "response", None)
        status = getattr(response, "status_code", None)
        if not token.is_file():
            raise MailReportError("Chưa cấp quyền gửi Gmail. Chạy CAU_HINH_GUI_MAIL.bat.") from None
        if status == 403:
            reason = _google_error_reason(response)
            if reason in ("accessNotConfigured", "SERVICE_DISABLED"):
                message = (
                    "Gmail API chưa được bật trong dự án Google Cloud của OAuth. "
                    "Bật Gmail API trong đúng dự án đang chứa OAuth Client rồi cấu hình lại Gmail."
                )
            elif reason in ("insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"):
                message = (
                    "Quyền gửi Gmail chưa được cấp cho phiên OAuth. "
                    "Chạy lại CAU_HINH_GUI_MAIL.bat và chấp thuận quyền gửi thư."
                )
            elif reason in ("domainPolicy", "access_denied"):
                message = (
                    "Chính sách Google Workspace đang chặn ứng dụng gửi Gmail. "
                    "Nhờ quản trị viên cho phép OAuth/Gmail API cho tài khoản này."
                )
            elif reason == "failedPrecondition":
                message = (
                    "Tài khoản Gmail chưa sẵn sàng gửi thư qua API. "
                    "Kiểm tra Gmail đã được bật cho tài khoản hoặc liên hệ quản trị viên."
                )
            else:
                message = (
                    "Google từ chối gửi Gmail (HTTP 403). Kiểm tra Gmail API đã bật trong "
                    "đúng dự án OAuth và tài khoản có quyền gửi thư."
                )
            raise MailReportError(message) from None
        if delivery_started and (type(status) is not int or status >= 500):
            raise MailDeliveryUncertain(
                "Không xác định được Gmail đã nhận thư hay chưa; không gửi lại để tránh trùng."
            ) from None
        detail = f" HTTP {status}." if type(status) is int and 100 <= status <= 599 else ""
        raise MailReportError("Gmail chưa xác nhận gửi thư." + detail) from None


def _google_error_reason(response):
    try:
        body = response.json()
    except (AttributeError, ValueError):
        return ""
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    if not isinstance(error, dict):
        return ""
    errors = error.get("errors", [])
    for item in errors if isinstance(errors, list) else []:
        if isinstance(item, dict) and isinstance(item.get("reason"), str):
            return item["reason"]
    details = error.get("details", [])
    for item in details if isinstance(details, list) else []:
        if isinstance(item, dict) and isinstance(item.get("reason"), str):
            return item["reason"]
    return error.get("status", "") if isinstance(error.get("status"), str) else ""


def _reserve_month_thread(cx, sender, month, report_date=None, *, adopt_legacy=True):
    def can_continue(row):
        if row[3] == "ready":
            return True
        # A failed daily report must not lock all later reports in the month.
        # Keep same-day uncertain sends and active sends blocked against duplicates.
        return (
            row[3] == "uncertain"
            and report_date is not None
            and report_date > datetime.fromtimestamp(row[4]).date()
        )

    row = cx.execute(
        """SELECT thread_id,message_id,references_header,state,updated_at
           FROM email_month_threads WHERE sender=? AND month=?""",
        (sender, month),
    ).fetchone()
    if row is None:
        legacy = cx.execute(
            """SELECT thread_id,message_id,references_header,state,updated_at
               FROM email_month_threads WHERE sender='' AND month=?""",
            (month,),
        ).fetchone()
        if legacy:
            if not can_continue(legacy):
                raise MailReportError(
                    "Luồng email tháng này đang xử lý hoặc chưa rõ kết quả gửi. "
                    "Kiểm tra Gmail trước khi thử lại để tránh trùng thư."
                )
            if adopt_legacy:
                cx.execute(
                    "UPDATE email_month_threads SET sender=? WHERE sender='' AND month=?",
                    (sender, month),
                )
                row = legacy
    if row and not can_continue(row):
        raise MailReportError(
            "Luồng email tháng này đang xử lý hoặc chưa rõ kết quả gửi. "
            "Kiểm tra Gmail trước khi thử lại để tránh trùng thư."
        )
    cx.execute(
        """INSERT INTO email_month_threads
           (sender,month,thread_id,message_id,references_header,state,updated_at)
           VALUES(?,?,?,?,?,'sending',?)
           ON CONFLICT(sender,month) DO UPDATE SET state='sending',updated_at=excluded.updated_at""",
        (
            sender,
            month,
            row[0] if row else "",
            row[1] if row else "",
            row[2] if row else "",
            time.time(),
        ),
    )
    if not row:
        return None
    return {
        "thread_id": row[0],
        "message_id": row[1],
        "references_header": row[2],
        "previous_state": row[3],
        "previous_updated_at": row[4],
    }


def _finish_month_thread(db, result, rotation_next_index=None):
    try:
        with closing(sqlite3.connect(db)) as cx, cx:
            changed = cx.execute(
                """UPDATE email_month_threads
                   SET thread_id=?,message_id=?,references_header=?,state='ready',updated_at=?
                   WHERE sender=? AND month=? AND state='sending'""",
                (
                    result["thread_id"],
                    result["message_id"],
                    result["references_header"],
                    time.time(),
                    result["sender"],
                    result["month"],
                ),
            )
            if changed.rowcount != 1:
                raise MailDeliveryUncertain(
                    "Gmail đã nhận thư nhưng không lưu được trạng thái luồng; "
                    "kiểm tra Gmail trước khi thử lại."
                )
            if rotation_next_index is not None:
                cx.execute(
                    "UPDATE email_sender_rotation SET next_index=? WHERE id=1",
                    (rotation_next_index,),
                )
    except sqlite3.Error:
        raise MailDeliveryUncertain(
            "Gmail đã nhận thư nhưng không lưu được trạng thái luồng; "
            "kiểm tra Gmail trước khi thử lại."
        ) from None


def _fail_month_thread(db, sender, month, thread, uncertain):
    with closing(sqlite3.connect(db)) as cx, cx:
        if uncertain:
            cx.execute(
                """UPDATE email_month_threads SET state='uncertain',updated_at=?
                   WHERE sender=? AND month=? AND state='sending'""",
                (time.time(), sender, month),
            )
        elif thread is None:
            cx.execute(
                """DELETE FROM email_month_threads
                   WHERE sender=? AND month=? AND state='sending' AND thread_id=''""",
                (sender, month),
            )
        else:
            previous_state = thread.get("previous_state", "ready")
            updated_at = (
                thread.get("previous_updated_at", time.time())
                if previous_state == "uncertain"
                else time.time()
            )
            cx.execute(
                """UPDATE email_month_threads SET state=?,updated_at=?
                   WHERE sender=? AND month=? AND state='sending'""",
                (previous_state, updated_at, sender, month),
            )


def _cleanup_email_reports(db, data_dir, template_path):
    """Remove generated workbooks after delivery, preserving the template and live jobs."""
    deleted = 0
    remaining = 0
    with _report_files_lock:
        try:
            report_dir = (Path(data_dir) / "email-reports").resolve()
            template = Path(template_path).resolve()
            with closing(sqlite3.connect(db)) as cx:
                active = {
                    Path(row[0]).resolve()
                    for row in cx.execute(
                        """SELECT report_path FROM pending_email_reports
                           WHERE state='sending' OR (state='pending' AND created_at>?)""",
                        (time.time() - 1800,),
                    )
                }
            files = list(report_dir.iterdir()) if report_dir.is_dir() else []
        except (OSError, RuntimeError, sqlite3.Error):
            return {"deleted": 0, "remaining": None, "complete": False}
        for path in files:
            if path.suffix.lower() != ".xlsx":
                continue
            try:
                target = path.resolve()
                if (
                    target == template
                    or target in active
                    or path.is_symlink()
                    or not path.is_file()
                ):
                    continue
                path.unlink(missing_ok=True)
                deleted += 1
            except (OSError, RuntimeError):
                remaining += 1
    return {"deleted": deleted, "remaining": remaining, "complete": remaining == 0}


def confirm(db, data_dir, owner):
    config = _configuration(data_dir)
    from .mail_threads import preferences

    config["preferred_threads"] = preferences(db, config["sender"])
    expired = False
    with closing(sqlite3.connect(db)) as cx, cx:
        _initialize(cx)
        cx.execute("BEGIN IMMEDIATE")
        cx.execute("INSERT OR IGNORE INTO email_sender_rotation(id,next_index) VALUES(1,0)")
        row = cx.execute(
            """SELECT report_path,created_at,state,sender,recipients,subject,total_orders,
                      report_date,mail_preview
               FROM pending_email_reports WHERE owner=?""",
            (owner,),
        ).fetchone()
        if not row or row[2] != "pending":
            raise MailReportError(
                "Không có email đang chờ xác nhận. Gửi `tạo phiếu gửi mail` trước."
            )
        if time.time() - row[1] >= 1800:
            cx.execute(
                "UPDATE pending_email_reports SET state='expired',detail=? WHERE owner=?",
                ("Lượt xác nhận đã hết hạn.", owner),
            )
            expired = True
        else:
            if type(row[6]) is not int or row[6] < 0:
                raise MailReportError("Phiếu chờ gửi chưa có tổng số đơn. Hãy tạo lại phiếu Excel.")
            report_path = Path(row[0]).resolve()
            report_dir = (Path(data_dir) / "email-reports").resolve()
            if report_path.parent != report_dir or report_path.suffix.lower() != ".xlsx":
                raise MailReportError("Đường dẫn file chờ gửi không hợp lệ.")
            try:
                recipients = json.loads(row[4])
            except (TypeError, ValueError):
                raise MailReportError(
                    "Email chờ gửi có cấu hình người nhận không hợp lệ."
                ) from None
            if not isinstance(recipients, list) or any(not _email(value) for value in recipients):
                raise MailReportError("Email chờ gửi có cấu hình người nhận không hợp lệ.")
            report_date = _report_date(row[7], report_path, row[1])
            month = report_date.strftime("%Y-%m")
            try:
                saved_preview = json.loads(row[8]) if row[8] else None
            except (TypeError, ValueError):
                raise MailReportError(
                    "Thông tin luồng của phiếu chờ không hợp lệ. Hãy tạo lại phiếu."
                ) from None
            if config.get("sender_policy") == "account" and not isinstance(saved_preview, dict):
                raise MailReportError(
                    "Phiếu cũ chưa kiểm tra luồng theo tài khoản Gmail. Hãy tạo lại phiếu trước khi gửi."
                )
            rotation = cx.execute(
                "SELECT next_index FROM email_sender_rotation WHERE id=1"
            ).fetchone()
            month_senders = (
                []
                if _account_sender(config)
                else cx.execute(
                    """SELECT sender,state FROM email_month_threads
                   WHERE month=? AND sender!=''""",
                    (month,),
                ).fetchall()
            )
            if len(month_senders) > 1:
                raise MailReportError(
                    "Tháng này đã có luồng từ nhiều tài khoản Gmail. "
                    "Bot không thể ghép các luồng cũ thành một luồng."
                )
            assigned_this_month = not month_senders and not _account_sender(config)
            if _account_sender(config):
                sender = config["sender"]
                if str(row[3]).casefold() != sender.casefold():
                    raise MailReportError(
                        f"Phiếu đang chờ được tạo bằng {row[3]}, Gmail hiện tại là {sender}. "
                        "Hãy tạo lại phiếu để kiểm tra đúng tài khoản trước khi gửi."
                    )
                sender_index = 0
            elif month_senders:
                sender = month_senders[0][0]
                if sender.casefold() not in {item.casefold() for item in config["senders"]}:
                    raise MailReportError(
                        f"Luồng tháng này thuộc {sender}; hãy thêm tài khoản đó vào danh sách gửi "
                        "để tiếp tục cùng luồng."
                    )
                sender_index = next(
                    index
                    for index, value in enumerate(config["senders"])
                    if value.casefold() == sender.casefold()
                )
            else:
                sender_index = rotation[0] % len(config["senders"])
                sender = config["senders"][sender_index]
            token = _sender_token(
                data_dir, {**config, "sender": sender, "primary_sender": config["sender"]}
            )
            if not token.is_file():
                raise MailReportError(
                    f"Chưa cấp quyền gửi cho {sender}. Chạy CAU_HINH_GUI_MAIL.bat để thêm tài khoản."
                )
            thread = _reserve_month_thread(
                cx, sender, month, report_date, adopt_legacy=not _account_sender(config)
            )
            changed = cx.execute(
                "UPDATE pending_email_reports SET state='sending' WHERE owner=? AND state='pending'",
                (owner,),
            )
            if changed.rowcount != 1:
                raise MailReportError("Email đã được xác nhận ở nơi khác hoặc không còn chờ gửi.")
            cx.execute(
                """INSERT INTO email_delivery_history
                   (sender,report_path,report_date,state,updated_at) VALUES(?,?,?,'sending',?)""",
                (sender, str(report_path), report_date.isoformat(), time.time()),
            )
    if expired:
        raise MailReportError("Lượt xác nhận đã hết hạn. Hãy tạo phiếu Excel mới.")
    report_date = _report_date(row[7], report_path, row[1])
    config = {
        **config,
        "sender": sender,
        "primary_sender": config["sender"],
        "recipients": recipients,
        "mail_preview": saved_preview,
    }
    subject = _month_subject(report_date)
    try:
        result = _send_gmail(data_dir, config, report_path, subject, report_date, row[6], thread)
    except MailPreviewChanged as error:
        _fail_month_thread(db, sender, month, thread, False)
        with closing(sqlite3.connect(db)) as cx, cx:
            cx.execute(
                "UPDATE pending_email_reports SET state='pending',mail_preview=?,detail=? WHERE owner=? AND state='sending'",
                (json.dumps(error.preview, ensure_ascii=False), str(error), owner),
            )
            cx.execute(
                "UPDATE email_delivery_history SET state='review',detail=?,updated_at=? WHERE sender=? AND report_path=? AND state='sending'",
                (str(error), time.time(), sender, str(report_path)),
            )
        return {
            "ok": False,
            "code": "email_preview_changed",
            "message": str(error)
            + "\n"
            + _preview_message(error.preview)
            + "\nGiữ nguyên Excel. Nếu đúng, gửi lại: xác nhận gửi mail",
            "data": {"mail_preview": error.preview, "confirmation_required": True},
        }
    except MailReportError as error:
        _fail_month_thread(
            db,
            config["sender"],
            report_date.strftime("%Y-%m"),
            thread,
            isinstance(error, MailDeliveryUncertain),
        )
        with closing(sqlite3.connect(db)) as cx, cx:
            cx.execute(
                "UPDATE email_delivery_history SET state=?,detail=?,updated_at=? WHERE sender=? AND report_path=? AND state='sending'",
                (
                    "uncertain" if isinstance(error, MailDeliveryUncertain) else "error",
                    str(error),
                    time.time(),
                    sender,
                    str(report_path),
                ),
            )
            cx.execute(
                "UPDATE pending_email_reports SET state='error',detail=? WHERE owner=? AND state='sending'",
                (str(error), owner),
            )
        raise
    except Exception:
        _fail_month_thread(db, config["sender"], report_date.strftime("%Y-%m"), thread, True)
        with closing(sqlite3.connect(db)) as cx, cx:
            cx.execute(
                "UPDATE email_delivery_history SET state='uncertain',updated_at=? WHERE sender=? AND report_path=? AND state='sending'",
                (time.time(), sender, str(report_path)),
            )
            cx.execute(
                "UPDATE pending_email_reports SET state='error',detail=? WHERE owner=? AND state='sending'",
                ("Không xác định được kết quả gửi Gmail; không tự gửi lại.", owner),
            )
        raise MailReportError(
            "Không xác định được kết quả gửi Gmail; không tự gửi lại để tránh trùng thư."
        ) from None
    try:
        _finish_month_thread(
            db,
            result,
            (sender_index + 1) % len(config["senders"]) if assigned_this_month else None,
        )
    except MailDeliveryUncertain as error:
        with closing(sqlite3.connect(db)) as cx, cx:
            cx.execute(
                "UPDATE email_delivery_history SET state='uncertain',detail=?,updated_at=? WHERE sender=? AND report_path=? AND state='sending'",
                (str(error), time.time(), sender, str(report_path)),
            )
            cx.execute(
                "UPDATE pending_email_reports SET state='error',detail=? "
                "WHERE owner=? AND state='sending'",
                (str(error), owner),
            )
        raise
    with closing(sqlite3.connect(db)) as cx, cx:
        label_warning = (
            " Thư đã gửi nhưng chưa gắn được nhãn "
            + config["gmail_label"]
            + "; không gửi lại phiếu này. Bot giữ mã luồng để tiếp tục đúng tháng."
            if not result.get("label_applied", True)
            else ""
        )
        cx.execute(
            "UPDATE email_delivery_history SET state='sent',thread_id=?,detail=?,updated_at=? WHERE sender=? AND report_path=? AND state='sending'",
            (result["thread_id"], label_warning, time.time(), sender, str(report_path)),
        )
        cx.execute(
            "UPDATE pending_email_reports SET state='sent',detail=? WHERE owner=? AND state='sending'",
            ("Gmail đã chấp nhận email." + label_warning, owner),
        )
    with _report_files_lock:
        cleanup = _cleanup_email_reports(db, data_dir, config["template_path"])
        try:
            file_deleted = not report_path.exists()
        except OSError:
            file_deleted = False
    cleanup_message = (
        f" Đã dọn {cleanup['deleted']} file Excel phát sinh; giữ nguyên file mẫu gốc."
        if cleanup["complete"]
        else " Thư đã gửi thành công nhưng chưa dọn hết file Excel; "
        "kiểm tra file đang mở hoặc quyền xóa, không gửi lại thư."
    )
    delivery_action = "đã Reply all trong luồng" if result.get("reply_all") else "đã bắt đầu luồng"
    return {
        "ok": True,
        "command": "email.confirm",
        "message": f"Gmail đã chấp nhận gửi phiếu Excel và {delivery_action} tháng "
        + report_date.strftime("%m/%Y")
        + f" bằng tài khoản {config['sender']}"
        + " đến "
        + ", ".join(result.get("recipients", config["recipients"]))
        + "."
        + label_warning
        + cleanup_message,
        "data": {
            "filename": report_path.name,
            "sender": config["sender"],
            "recipients": result.get("recipients", config["recipients"]),
            "month": report_date.strftime("%Y-%m"),
            "reply_all": result.get("reply_all", False),
            "label_applied": result.get("label_applied", True),
            "file_deleted": file_deleted,
            "deleted_files": cleanup["deleted"],
            "cleanup_remaining": cleanup["remaining"],
            "cleanup_complete": cleanup["complete"],
        },
    }
