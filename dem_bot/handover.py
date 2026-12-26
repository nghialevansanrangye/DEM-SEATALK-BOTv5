"""Read daily SPX attachments and reconcile tracking IDs. Never sends mail."""

import io
import json
import re
import unicodedata
import uuid
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
import xml.etree.ElementTree as ET
from xml.dom import minidom

from . import mail_report as mail
from .ri_sheet import open_session, _get
from .spreadsheet_io import read_xlsx, xlsx_sheet_names, M
from .performance import measure

from .source_settings import sheet_id as configured_sheet_id

GID = 606998791
TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "SPX_handover_template.xlsx"
TRACKING = re.compile(r"SPXVN[0-9]+[A-Z]*", re.I)


def plain(value):
    value = unicodedata.normalize("NFD", str(value).casefold()).replace("đ", "d")
    return " ".join("".join(c for c in value if not unicodedata.combining(c)).split())


def matches_subject(subject, day):
    text = plain(subject)
    if not re.search(r"don hang tra shopee kho da nang\s*[_-]?\s*spx express\b", text):
        return False
    dates = re.findall(r"(?<!\d)(\d{1,2})[/-](\d{1,2})[/-](\d{4})(?!\d)", text)
    return (str(day.day), str(day.month), str(day.year)) in [
        tuple(str(int(p)) for p in parts) for parts in dates
    ]


def original_handover(subject, day):
    # Warehouse replies contain their own reconciliation workbook, not a new handover.
    return not re.match(r"^(?:re|fw|fwd)\s*:", plain(subject)) and matches_subject(subject, day)


def tracking(value):
    value = str(value).strip().upper()
    return value if TRACKING.fullmatch(value) else None


def extract_codes(content):
    """Locate tracking columns by values; refuse differing candidate columns."""
    if len(content) > mail.MAX_WORKBOOK_BYTES:
        raise mail.MailReportError("Excel đính kèm vượt 20 MB.")
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        if sum(i.file_size for i in archive.infolist()) > mail.MAX_UNCOMPRESSED_BYTES:
            raise mail.MailReportError("Excel giải nén quá lớn.")
        names = [name for name, _ in xlsx_sheet_names(archive)]
    codes = set()
    for name in names:
        rows = read_xlsx(content, name)["rows"]
        columns = {}
        for row in rows:
            for index, value in enumerate(row):
                code = tracking(value)
                if code:
                    columns.setdefault(index, set()).add(code)
        candidates = list(columns.values())
        if candidates and any(c != candidates[0] for c in candidates[1:]):
            raise mail.MailReportError(
                "Excel có nhiều cột mã SPXVN khác nhau; cần xác định cột đúng."
            )
        if candidates:
            codes.update(candidates[0])
    return codes


def gmail_get(session, endpoint, **params):
    response = session.get(
        "https://gmail.googleapis.com/gmail/v1/users/me/" + endpoint, params=params, timeout=30
    )
    if response.status_code != 200:
        raise mail.MailReportError(
            f"Không đọc được Gmail (HTTP {response.status_code}). Kiểm tra quyền đọc thư."
        )
    return response.json()


def parts(payload):
    yield payload
    for child in payload.get("parts", []):
        yield from parts(child)


def read_mail(data_dir, day):
    from .spx_handover_source import read_sources as read_mail_sources

    return read_mail_sources(data_dir, day, gmail_get=gmail_get, extract_codes=extract_codes)


def read_received(data_dir, day, notes=None):
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + configured_sheet_id(
        data_dir, "handover"
    )
    with open_session(data_dir) as session:
        metadata = _get(session, base, fields="sheets.properties")
        props = next(
            p["properties"] for p in metadata["sheets"] if p["properties"]["sheetId"] == GID
        )
        sheet = "'" + props["title"].replace("'", "''") + "'!"
        stamp = _get(
            session, base + "/values/" + quote(sheet + "C2", safe=""), valueRenderOption="FORMULA"
        ).get("values", [[]])[0]
        value = stamp[0] if stamp else ""
        automatic_today = isinstance(value, str) and value.replace(" ", "").upper() == "=TODAY()"
        if automatic_today:
            sheet_day = day
            if notes is not None:
                notes.append(
                    "C2 là TODAY(): đang dùng Total WH hiện có; cần xác nhận danh sách WH thuộc ngày "
                    + day.strftime("%d/%m/%Y")
                    + "."
                )
        elif isinstance(value, (int, float)):
            sheet_day = date(1899, 12, 30) + timedelta(days=int(value))
        else:
            sheet_day = None
            for fmt in ("%d/%m/%Y", "%d-%b-%Y", "%Y-%m-%d"):
                try:
                    sheet_day = datetime.strptime(str(value), fmt).date()
                    break
                except ValueError:
                    pass
        if sheet_day != day:
            raise mail.MailReportError(
                "Ngày C2 của Total thực nhận chưa khớp ngày đối soát; cập nhật dữ liệu kho trước."
            )
        rows = _get(
            session,
            base
            + "/values/"
            + quote(sheet + "P14:P" + str(props["gridProperties"]["rowCount"]), safe=""),
        ).get("values", [])
    header = next(
        (index for index, row in enumerate(rows[:2]) if row and "total whs" in plain(row[0])), None
    )
    if header is None:
        raise mail.MailReportError(
            "Cột P không còn là Total WHs thực nhận; cần kiểm tra cấu trúc sheet."
        )
    codes = set()
    for row in rows[header + 1 :]:
        if not row or not str(row[0]).strip():
            continue
        code = tracking(row[0])
        if not code:
            continue
        codes.add(code)
    if not codes:
        raise mail.MailReportError(
            "Total thực nhận không còn mã SPXVN sau khi lọc; chưa kết luận toàn bộ đơn bị thiếu."
        )
    return sorted(codes)


def fill_template(content, sent, received, day, excluded_extra=()):
    excluded_extra = set(excluded_extra)
    """Keep the existing template package and formatting; update only Sheet1 A:G."""
    sent, received = sorted(set(sent)), sorted(set(received))
    if max(len(sent), len(received)) > 1485:
        raise mail.MailReportError("Danh sách vượt 1.485 mã của mẫu; cần mở rộng mẫu trước.")
    sent_set, received_set = set(sent), set(received)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        path = dict(xlsx_sheet_names(archive))["Sheet1"]
        original_sheet = archive.read(path)
        root = ET.fromstring(original_sheet)
        cells = {c.get("r"): c for c in root.iter(M + "c")}
        sheet_data = root.find(M + "sheetData")
        rows = {int(r.get("r")): r for r in sheet_data.findall(M + "row")}

        def put(ref, value, formula=None):
            if ref not in cells:
                column = re.match(r"[A-Z]+", ref).group()
                number = int(ref[len(column) :])
                if number < 16:
                    raise mail.MailReportError("File mẫu thiếu ô " + ref)
                if number not in rows:
                    row = ET.Element(M + "row", {"r": str(number)})
                    following = next((r for r in sheet_data if int(r.get("r")) > number), None)
                    if following is None:
                        sheet_data.append(row)
                    else:
                        sheet_data.insert(list(sheet_data).index(following), row)
                    rows[number] = row
                attrs = {"r": ref}
                style = cells.get(column + "16")
                if style is not None and style.get("s") is not None:
                    attrs["s"] = style.get("s")
                cell = ET.Element(M + "c", attrs)
                row = rows[number]
                row.append(cell)
                row[:] = sorted(row, key=lambda c: mail._column_index(c.get("r", "")))
                cells[ref] = cell
            cell = cells[ref]
            mail._set_cell(cell, value, inline=isinstance(value, str))
            if formula:
                if isinstance(value, str):
                    mail._set_cell(cell, None)
                    cell.set("t", "str")
                    ET.SubElement(cell, M + "v").text = value
                cell.insert(0, ET.Element(M + "f"))
                cell.find(M + "f").text = formula

        put("B2", (day - date(1899, 12, 30)).days)
        for i in range(16, 1501):
            offset = i - 16
            left = sent[offset] if offset < len(sent) else ""
            right = received[offset] if offset < len(received) else ""
            put(f"A{i}", offset + 1 if left or right else None)
            put(f"B{i}", left or None)
            put(f"D{i}", right or None)
            put(f"C{i}", int(bool(left)), f'IF(B{i}<>"",COUNTIF(B:B,B{i}),0)')
            put(f"E{i}", int(bool(right)), f'IF(D{i}<>"",COUNTIF(D:D,D{i}),0)')
            put(
                f"F{i}",
                "-" if not left else "đã nhận" if left in received_set else "thiếu",
                f'IF(B{i}="","-",IF(COUNTIF($D$16:$D$1500,B{i})>0,"đã nhận","thiếu"))',
            )
            put(
                f"G{i}",
                (
                    "-"
                    if not right or right in excluded_extra
                    else "đã nhận" if right in sent_set else "dư"
                ),
                (
                    '"-"'
                    if right in excluded_extra
                    else f'IF(D{i}="","-",IF(COUNTIF($B$16:$B$1500,D{i})>0,"đã nhận","dư"))'
                ),
            )
        for ref, count, formula in [
            ("C15", len(sent), "SUM(C16:C1500)"),
            ("E15", len(received), "SUM(E16:E1500)"),
            ("F15", len(sent_set - received_set), 'COUNTIF(F16:F1500,"thiếu")'),
            ("G15", len(received_set - sent_set - set(excluded_extra)), 'COUNTIF(G16:G1500,"dư")'),
        ]:
            put(ref, count, formula)
        output = io.BytesIO()
        # Preserve the worksheet root verbatim: mc:Ignorable refers to namespace
        # prefixes that ElementTree otherwise renames or drops during serialization.
        updated_sheet, replacements = re.subn(
            rb"<(?:[A-Za-z_][\w.-]*:)?sheetData\b[^>]*>.*?</(?:[A-Za-z_][\w.-]*:)?sheetData>",
            lambda _: ET.tostring(sheet_data, encoding="utf-8"),
            original_sheet,
            flags=re.S,
        )
        if replacements != 1:
            raise mail.MailReportError("Không xác định được vùng dữ liệu trong file mẫu.")
        package_updates = {path: updated_sheet}
        # Formulas have changed (including removal of TODAY). Excel must rebuild
        # the calculation chain instead of opening references to removed formulas.
        for package_path, tag, attr, suffix in [
            ("xl/_rels/workbook.xml.rels", "Relationship", "Type", "/calcChain"),
            ("[Content_Types].xml", "Override", "PartName", "/xl/calcChain.xml"),
        ]:
            doc = minidom.parseString(archive.read(package_path))
            for node in list(doc.getElementsByTagName(tag)):
                if node.getAttribute(attr).endswith(suffix):
                    node.parentNode.removeChild(node)
            package_updates[package_path] = doc.toxml(encoding="utf-8")
        doc = minidom.parseString(archive.read("xl/workbook.xml"))
        calc = doc.getElementsByTagName("calcPr")
        node = calc[0] if calc else doc.createElement("calcPr")
        if not calc:
            doc.documentElement.appendChild(node)
        for key, value in [("calcMode", "auto"), ("fullCalcOnLoad", "1"), ("forceFullCalc", "1")]:
            node.setAttribute(key, value)
        package_updates["xl/workbook.xml"] = doc.toxml(encoding="utf-8")
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
            for item in archive.infolist():
                if item.filename != "xl/calcChain.xml":
                    target.writestr(
                        item,
                        (
                            package_updates[item.filename]
                            if item.filename in package_updates
                            else archive.read(item.filename)
                        ),
                    )
    return output.getvalue()


def run(data_dir, day=None, owner=None):
    from . import handover_wms, handover_spx

    day = day or datetime.now(timezone(timedelta(hours=7))).date()
    with measure(Path(data_dir).resolve(), "handover.gmail"):
        sent, sources = read_mail(data_dir, day)
    mail_source_notes = sorted(
        {source["date_warning"] for source in sources if source.get("date_warning")}
    )
    trips = {s.get("trip_id") for s in sources if s.get("trip_id")}
    if trips:
        mail_source_notes.append(f"Đã gộp {len(trips)} chuyến LH, {len(sources)} file; {len(sent)} mã vận đơn duy nhất.")
        for trip in sorted(trips):
            sample = next(s for s in sources if s.get("trip_id") == trip)
            mail_source_notes.append(f"LH {trip}: {sample.get('code_count', 0)} mã.")
    duplicates = sorted({code for s in sources for code in s.get("duplicate_trip_codes", [])})
    if duplicates:
        mail_source_notes.append(f"Có {len(duplicates)} mã ở nhiều chuyến, mỗi mã chỉ tính một lần: " + ", ".join(duplicates))
    if len({s.get("thread_id") for s in sources}) > 1:
        mail_source_notes.append("Đã gộp nhiều luồng để đối soát; gửi Reply all vẫn cần xác định một luồng, chưa tự chọn người nhận.")
    source_notes = []
    with measure(Path(data_dir).resolve(), "handover.sheet"):
        received = read_received(data_dir, day, notes=source_notes)
    original_received = list(received)
    with measure(Path(data_dir).resolve(), "handover.wms"):
        evidence = handover_wms.check(set(sent) ^ set(received))
    comparison = handover_wms.reconcile(sent, received, evidence)
    received = comparison["received"]
    candidates = set(received) - set(sent)
    spx_error = None
    try:
        with measure(Path(data_dir).resolve(), "handover.spx"):
            statuses = handover_spx.query(Path(data_dir).parent, set(sent) ^ set(original_received))
    except handover_spx.SpxError as error:
        statuses = {}
        spx_error = str(error)
    except Exception:
        statuses = {}
        spx_error = "Không đọc được trạng thái SPX do lỗi tra cứu."
    excluded = sorted(
        code
        for code in candidates
        if handover_spx._state(statuses.get(code, "unknown")) == "returned"
    )
    spx_unknown = sorted(
        code
        for code in candidates
        if handover_spx._state(statuses.get(code, "unknown")) not in ("returned", "other")
    )
    template = TEMPLATE
    if not template.is_file():
        raise mail.MailReportError(
            "Thiếu mẫu đối soát SPX tích hợp trong ứng dụng."
        )
    content = fill_template(template.read_bytes(), sent, received, day, excluded_extra=excluded)
    folder = Path(data_dir) / "handover" / (day.isoformat() + "-" + uuid.uuid4().hex[:10])
    folder.mkdir(parents=True)
    report = folder / ("DOI-SOAT-SPX-" + day.isoformat() + ".xlsx")
    report.write_bytes(content)
    result = {
        "revision": uuid.uuid4().hex,
        "draft_source": {"sent_codes": list(sent), "received_codes": list(received),
                         "spx_statuses": statuses},
        "date": day.isoformat(),
        "sent_count": len(sent),
        "received_count": len(received),
        "missing": sorted(set(sent) - set(received)),
        "extra": sorted(candidates - set(excluded)),
        "sources": sources,
        "source_notes": source_notes,
        "mail_source_notes": mail_source_notes,
        "report_path": str(report.resolve()),
    }
    result.update(
        {
            "original_received_count": len(original_received),
            "added_from_wms": comparison["added_from_wms"],
            "wms_checks": evidence,
            "unknown": comparison["unknown"],
            "excluded_returned_extra": excluded,
            "spx_unknown_extra": spx_unknown,
            "email_ready": True,
        }
    )
    body = handover_wms.email_body(
        day, len(sent), len(received), result["missing"], result["extra"],
        unknown=sorted(set(comparison['unknown']) | set(spx_unknown))
    )
    result["email_body"] = body
    (folder / "email-body.txt").write_text(body, encoding="utf-8")
    if result['unknown'] or result['spx_unknown_extra']:
        (folder / "WMS-CAN-KIEM-TRA.txt").write_text(
            "Chưa xác định được Arriving; nội dung mail mới là bản tạm:\n"
            + "\n".join(result["unknown"]),
            encoding="utf-8",
        )
    (folder / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if owner is not None:
        from .handover_mail import prepare

        prepare(data_dir, owner, result)
    bot_extra = sorted(candidates)
    summary = (
        f"Kho VND xác nhận bàn giao ngày {day:%d/%m/%Y}\n"
        f"- Tổng số đơn đã nhận: {len(received)}/{len(sent)} đơn\n"
        f'- WH nhận thiếu: {len(result["missing"])} đơn\n'
        + "".join(code + "\n" for code in result["missing"])
        + f"- WH nhận dư: {len(bot_extra)} đơn\n"
        + "".join(code + "\n" for code in bot_extra)
        + (
            f'Bản tạm: {len(result["unknown"])} đơn chưa xác định WMS.\n'
            if result["unknown"]
            else ""
        )
        + ("Cần xác nhận dữ liệu WH đúng ngày.\n" if source_notes else "")
        + "".join(note + "\n" for note in mail_source_notes)
        + (
            f"Đã loại {len(excluded)} đơn dư có trạng thái Return SOC Returned khỏi phần dư trong mail.\n"
            if excluded
            else ""
        )
        + (
            f"Chưa xác minh SPX cho {len(spx_unknown)} đơn dư; chưa thể gửi mail.\n"
            if spx_unknown
            else ""
        )
        + "Có thể chỉnh bảng đơn dư trong bản nháp rồi bấm Cập nhật trước khi gửi.\n"
        + ("Chưa gửi mail. Gõ: xác nhận gửi mail SPX"
           if len({s.get("thread_id") for s in sources}) == 1
           else "Chưa gửi mail: báo cáo gộp nhiều luồng, cần chọn luồng phản hồi trước khi gửi.")
    )
    spx_lines = ["Trạng thái SPX của các đơn thiếu/dư:"]
    if spx_error:
        spx_lines.append("Chưa tra được SPX: " + spx_error)
        spx_lines.append(
            "Nếu SPX yêu cầu đăng nhập lại, cần cập nhật phiên SPX của bot; đăng nhập WMS không thay phiên SPX."
        )
    for title, codes in (("WH nhận thiếu", result["missing"]), ("WH nhận dư", bot_extra)):
        spx_lines.append(f"- {title}: {len(codes)} đơn")
        spx_lines.extend(handover_spx._line(code, statuses) for code in codes)
    spx_message = "\n".join(spx_lines)
    return {
        "ok": True,
        "command": "handover.compare",
        "seatalk_messages": [summary, spx_message],
        "message": summary + "\n\n" + spx_message,
        "data": {k: v for k, v in result.items() if k != "sources"},
    }
