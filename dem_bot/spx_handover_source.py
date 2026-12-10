"""Discover original SPX handover mail and reconcile its date evidence.

Sync is on demand and read-only in Gmail. Sending and comparison stay in their
existing modules. Cache is an optimization, never evidence that a mail still exists.
"""

import base64
import binascii
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import re
import sqlite3
import unicodedata
import zipfile
from xml.etree.ElementTree import ParseError

from . import mail_report as mail
from .spx_handover_store import SourceCatalog

VN = timezone(timedelta(hours=7))
MAX_PAGES = 20
MAX_MESSAGES = 2000
HEADERS = {"subject", "from", "to", "cc", "message-id", "references", "date"}
POLICY_VERSION = 1


def _plain(value):
    text = unicodedata.normalize("NFD", str(value).casefold()).replace("đ", "d")
    return " ".join(c for c in "".join(x for x in text if not unicodedata.combining(x)).split())


def _original(subject):
    text = _plain(subject)
    return not re.match(r"^(?:re|fw|fwd)\s*:", text) and bool(
        re.search(r"don hang tra shopee kho da nang\s*[_-]?\s*spx express\b", text)
    )


def _dates(text, *, reference=None):
    """Return explicit calendar dates; yearless file dates use nearest sent year."""
    found = set()

    def iso_date(match):
        try:
            found.add(date(*(int(part) for part in match.groups())))
        except ValueError:
            raise mail.MailReportError(
                "Ngày trong tiêu đề hoặc tên file bàn giao SPX không hợp lệ."
            ) from None
        return " " * len(match.group())

    # Consume ISO dates first so 2026-12-06 cannot become 12 June.
    text = re.sub(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", iso_date, text)
    for match in re.finditer(
        r"(?<!\d)(\d{1,2})[./-](\d{1,2})(?:[./-](\d{4}))?(?!\d|[./-]\d)", text
    ):
        d, m, year = match.groups()
        if year is None and reference is None:
            continue
        try:
            if year:
                value = date(int(year), int(m), int(d))
            else:
                candidates = []
                for y in (reference.year - 1, reference.year, reference.year + 1):
                    try:
                        candidates.append(date(y, int(m), int(d)))
                    except ValueError:
                        pass
                if not candidates:
                    raise ValueError()
                value = min(candidates, key=lambda item: abs((item - reference).days))
            found.add(value)
        except ValueError:
            raise mail.MailReportError(
                "Ngày trong tiêu đề hoặc tên file bàn giao SPX không hợp lệ."
            ) from None
    return found


def _sent_day(message, headers):
    # internalDate is Gmail's timestamp. Use Date only for older fixtures/messages
    # without internalDate; never treat a timezone-less header as local time.
    try:
        stamp = message.get("internalDate")
        if stamp is not None:
            return datetime.fromtimestamp(int(stamp) / 1000, VN).date()
        parsed = parsedate_to_datetime(headers.get("date", ""))
        return parsed.astimezone(VN).date() if parsed.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _selection(day, subject, filename, sent_day):
    subject_days = _dates(subject)
    file_reference = sent_day or (next(iter(subject_days)) if len(subject_days) == 1 else None)
    file_days = _dates(filename, reference=file_reference)
    if len(file_days) > 1:
        raise mail.MailReportError(
            "Tên file SPX có nhiều ngày khác nhau; chưa xác định ngày bàn giao."
        )
    if file_days:
        file_day = next(iter(file_days))
        if file_day != day:
            if day in subject_days and sent_day == day:
                raise mail.MailReportError(
                    "Ngày tên file SPX khác ngày tiêu đề và ngày gửi; chưa chọn file."
                )
            return None
        if subject_days == {day} or sent_day == day:
            if subject_days != {day}:
                return f"Dùng file ngày {day:%d/%m/%Y}; tiêu đề lệch hoặc thiếu ngày (đã đối chiếu ngày gửi)."
            return ""
        raise mail.MailReportError(
            "Tên file khớp ngày nhưng ngày gửi/tiêu đề chưa xác nhận; chưa chọn file SPX."
        )
    if len(subject_days) > 1 and day in subject_days:
        raise mail.MailReportError("Tiêu đề SPX có nhiều ngày; chưa xác định ngày bàn giao.")
    return "" if subject_days == {day} else None


def _headers(payload):
    result = {}
    if not isinstance(payload, dict):
        raise mail.MailReportError("Gmail trả cấu trúc thư SPX không hợp lệ.")
    entries = payload.get("headers", [])
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise mail.MailReportError("Gmail trả header thư SPX không hợp lệ.")
    for entry in entries:
        key = str(entry.get("name", "")).lower()
        if key in HEADERS:
            if key in result:
                raise mail.MailReportError("Thư SPX có header trùng; chưa xác định nguồn.")
            value = entry.get("value", "")
            if not isinstance(value, str):
                raise mail.MailReportError("Gmail trả header thư SPX không hợp lệ.")
            result[key] = value
    return result


def _parts(payload, path="0"):
    if not isinstance(payload, dict) or path.count(".") > 30:
        raise mail.MailReportError("Cấu trúc tệp đính kèm SPX không hợp lệ.")
    yield path, payload
    children = payload.get("parts", [])
    if not isinstance(children, list):
        raise mail.MailReportError("Cấu trúc tệp đính kèm SPX không hợp lệ.")
    for index, child in enumerate(children):
        yield from _parts(child, f"{path}.{index}")


def _get(gmail_get, session, endpoint, **params):
    try:
        result = gmail_get(session, endpoint, **params)
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except mail.MailReportError:
        raise
    except Exception:
        raise mail.MailReportError(
            "Không đồng bộ được mail SPX; không dùng danh mục cũ để kết luận."
        ) from None


def _message_ids(gmail_get, session, day):
    start = int(datetime.combine(day - timedelta(days=2), time(), VN).timestamp())
    end = int(datetime.combine(day + timedelta(days=3), time(), VN).timestamp())
    queries = [
        f"has:attachment after:{start} before:{end}",
        "has:attachment subject:" + day.strftime("%d/%m/%Y"),
    ]
    identifiers = set()
    for query in queries:
        params = {"q": query, "maxResults": 100}
        tokens = set()
        for _ in range(MAX_PAGES):
            result = _get(gmail_get, session, "messages", **params)
            entries = result.get("messages", [])
            if not isinstance(entries, list) or any(
                not isinstance(entry, dict) for entry in entries
            ):
                raise mail.MailReportError(
                    "Gmail trả danh sách thư không hợp lệ; chưa đồng bộ SPX."
                )
            for entry in entries:
                ident = entry.get("id")
                if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
                    raise mail.MailReportError("Gmail trả mã thư không hợp lệ; chưa đồng bộ SPX.")
                identifiers.add(ident)
            if len(identifiers) > MAX_MESSAGES:
                raise mail.MailReportError(
                    "Quá nhiều mail ứng viên SPX; chưa đọc đủ nên dừng đối soát."
                )
            token = result.get("nextPageToken")
            if not token:
                break
            if not isinstance(token, str) or token in tokens:
                raise mail.MailReportError("Phân trang Gmail không ổn định; chưa đồng bộ SPX.")
            tokens.add(token)
            params["pageToken"] = token
        else:
            raise mail.MailReportError(
                "Quá nhiều mail ứng viên SPX; chưa đọc hết nên dừng đối soát."
            )
    return sorted(identifiers)


def _validate_body(body):
    if (
        not isinstance(body, dict)
        or not isinstance(body.get("size", 0), int)
        or body.get("size", 0) < 0
    ):
        raise mail.MailReportError("Dữ liệu tệp Excel SPX không hợp lệ.")
    if body.get("size", 0) > mail.MAX_WORKBOOK_BYTES:
        raise mail.MailReportError("Excel bàn giao SPX vượt 20 MB.")
    encoded = body.get("data", "")
    if not isinstance(encoded, str) or len(encoded) > (mail.MAX_WORKBOOK_BYTES * 4 // 3 + 4):
        raise mail.MailReportError("Dữ liệu Excel SPX thiếu hoặc quá lớn.")
    attachment_id = body.get("attachmentId")
    if attachment_id is not None and (
        not isinstance(attachment_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", attachment_id)
    ):
        raise mail.MailReportError("Mã tệp Excel SPX không hợp lệ.")


def _attachment(gmail_get, session, ident, body, extract_codes):
    _validate_body(body)
    if body.get("attachmentId"):
        body = _get(gmail_get, session, f"messages/{ident}/attachments/{body['attachmentId']}")
    _validate_body(body)
    encoded = body.get("data", "")
    try:
        content = base64.b64decode(
            encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
        )
        if not content or len(content) > mail.MAX_WORKBOOK_BYTES:
            raise ValueError()
        codes = sorted(extract_codes(content))
    except mail.MailReportError:
        raise
    except (ValueError, TypeError, binascii.Error, zipfile.BadZipFile, KeyError, ParseError):
        raise mail.MailReportError("Không đọc được Excel bàn giao SPX; chưa đối soát.") from None
    return {"sha256": hashlib.sha256(content).hexdigest(), "codes": codes}


def _valid_cached(value):
    return (
        isinstance(value, dict)
        and isinstance(value.get("sha256"), str)
        and bool(re.fullmatch(r"[a-f0-9]{64}", value["sha256"]))
        and isinstance(value.get("codes"), list)
        and all(
            isinstance(code, str) and re.fullmatch(r"SPXVN[0-9]+[A-Z]*", code)
            for code in value["codes"]
        )
    )


def read_sources(data_dir, day, *, gmail_get, extract_codes):
    config = mail._configuration(data_dir)
    account = config["sender"].casefold()
    token = mail.gmail_token_path(data_dir, config["sender"], config["sender"])
    with mail._authorized_session(token, mail.GMAIL_AUTH_SCOPES) as session:
        profile = _get(gmail_get, session, "profile")
        if str(profile.get("emailAddress", "")).casefold() != account:
            raise mail.MailReportError(
                "Tài khoản Gmail không khớp cấu hình đối soát SPX; chưa đọc danh mục."
            )
        try:
            catalog = SourceCatalog(data_dir, account)
            sources, updates, codes = [], [], set()
            originals = 0
            for ident in _message_ids(gmail_get, session, day):
                metadata = _get(
                    gmail_get,
                    session,
                    "messages/" + ident,
                    format="metadata",
                    metadataHeaders=sorted(HEADERS),
                )
                headers = _headers(metadata.get("payload", {}))
                if {"SENT", "DRAFT", "TRASH", "SPAM"} & set(
                    metadata.get("labelIds", [])
                ) or not _original(headers.get("subject", "")):
                    continue
                originals += 1
                message = _get(gmail_get, session, "messages/" + ident, format="full")
                payload = message.get("payload", {})
                headers = _headers(payload)
                if {"SENT", "DRAFT", "TRASH", "SPAM"} & set(
                    message.get("labelIds", [])
                ) or not _original(headers.get("subject", "")):
                    raise mail.MailReportError("Thư SPX thay đổi khi đang đọc; chạy lại đối soát.")
                sent_day = _sent_day(message, headers)
                for part_key, part in _parts(payload):
                    name = part.get("filename", "")
                    if not name or _plain(name).startswith(
                        ("doi-soat-spx", "doi soat spx", "bbbg")
                    ):
                        continue
                    if not name.lower().endswith((".xlsx", ".xlsm", ".xls", ".xlsb", ".csv")):
                        continue
                    warning = _selection(day, headers.get("subject", ""), name, sent_day)
                    if warning is None:
                        continue
                    if not name.lower().endswith((".xlsx", ".xlsm")):
                        raise mail.MailReportError(
                            "Mail bàn giao SPX có file chưa hỗ trợ; cần Excel .xlsx/.xlsm."
                        )
                    body = part.get("body", {})
                    _validate_body(body)
                    revision = hashlib.sha256(
                        json.dumps([POLICY_VERSION, name, body], sort_keys=True).encode()
                    ).hexdigest()
                    cached = catalog.cached(ident, part_key, revision)
                    value = (
                        cached
                        if _valid_cached(cached)
                        else _attachment(gmail_get, session, ident, body, extract_codes)
                    )
                    if not value["codes"]:
                        raise mail.MailReportError(
                            f"Đã đọc Excel {name} nhưng không có mã SPXVN; chưa đối soát."
                        )
                    source = {
                        "message_id": ident,
                        "thread_id": message.get("threadId"),
                        "headers": headers,
                        "filename": name,
                        "sha256": value["sha256"],
                        "date_warning": warning,
                        "handover_date": day.isoformat(),
                    }
                    sources.append(source)
                    updates.append((ident, part_key, revision, value))
                    codes.update(value["codes"])
            if sources:
                if len({s["sha256"] for s in sources}) > 1:
                    raise mail.MailReportError(
                        "Có nhiều file bàn giao SPX khác nhau cùng phù hợp ngày; chưa tự gộp hoặc chọn bản mới nhất. Cần xác định file đúng."
                    )
                if len({s["thread_id"] for s in sources}) != 1 or not sources[0]["thread_id"]:
                    raise mail.MailReportError(
                        "File SPX xuất hiện ở nhiều luồng mail hoặc thiếu luồng; chưa chọn nguồn Reply all."
                    )
                if len({s["message_id"] for s in sources}) > 1:
                    raise mail.MailReportError(
                        "Có nhiều thư gốc SPX cùng phù hợp; chưa xác định thư để Reply all."
                    )
            catalog.commit_sync(day, updates, sources)
        except (sqlite3.Error, OSError):
            raise mail.MailReportError(
                "Không đọc/ghi được danh mục mail SPX; chưa dùng dữ liệu cũ để đối soát."
            ) from None
    if not sources:
        if not originals:
            raise mail.MailReportError(
                f"Không tìm thấy thư bàn giao gốc SPX Đà Nẵng cho ngày {day:%d/%m/%Y} trong phạm vi tìm kiếm; chưa đọc Excel."
            )
        raise mail.MailReportError(
            f"Có thư SPX nhưng chưa tìm thấy Excel xác định được ngày {day:%d/%m/%Y}; kiểm tra ngày tiêu đề, tên file và ngày gửi."
        )
    return sorted(codes), sources
