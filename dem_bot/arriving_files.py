"""Bounded import preview and explicit Arriving workbook export; no WMS calls."""

import base64
import binascii
import io
import zipfile
import xml.etree.ElementTree as ET

from dem_tool import spreadsheet_io

HEADERS = [
    "Vận đơn",
    "Kho",
    "Nhà vận chuyển",
    "Tình trạng kiện",
    "Số kiện",
    "Trạng thái xử lý",
    "ASN",
    "Ghi chú",
    "Giờ scan UTC",
]
STATES = {
    "pending": "Chờ chạy",
    "checking": "Đang tra đơn",
    "submitting": "Đang Arrive",
    "done": "Đã Arrive",
    "error": "Lỗi",
    "uncertain": "Cần đối chiếu",
}


def preview(payload):
    encoded, kind = payload.get("content"), payload.get("kind")
    if kind not in ("xlsx", "csv") or not isinstance(encoded, str) or len(encoded) > 2800000:
        raise ValueError("Chọn XLSX/CSV tối đa 2 MB.")
    try:
        content = base64.b64decode(encoded, validate=True)
        if kind == "xlsx":
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                if (
                    len(z.infolist()) > 200
                    or sum(i.file_size for i in z.infolist()) > 8 * 1024 * 1024
                ):
                    raise ValueError("Excel vượt giới hạn giải nén 8 MB.")
                names = spreadsheet_io.xlsx_sheet_names(z)
                if len(names) != 1:
                    raise ValueError("Xuất riêng một sheet vận đơn để nhập Arriving.")
            rows = spreadsheet_io.read_xlsx(content, names[0][0], max_rows=501)["rows"]
        else:
            rows = spreadsheet_io.read_csv(content, max_rows=501)
    except (binascii.Error, zipfile.BadZipFile, KeyError, ET.ParseError):
        raise ValueError("Không đọc được file XLSX/CSV.") from None
    if not rows:
        raise ValueError("File không có vận đơn.")
    columns = [
        i
        for i, value in enumerate(rows[0])
        if str(value).strip().casefold() in {"vận đơn", "mã vận đơn", "lm tracking", "tracking"}
    ]
    if len(columns) != 1:
        raise ValueError("Cần đúng một cột có tiêu đề Vận đơn hoặc LM Tracking.")
    index = columns[0]
    codes = [
        str(r[index]).strip().upper() for r in rows[1:] if len(r) > index and str(r[index]).strip()
    ]
    if not codes:
        raise ValueError("Cột vận đơn không có mã.")
    return codes


def workbook(rows, template=False):
    headers = ["Vận đơn"] if template else HEADERS
    values = (
        [["SPXVN123456A"]]
        if template
        else [
            [
                r["code"],
                r["site"] or r["requested_site"],
                r["carrier"],
                r["quality"],
                "1",
                STATES[r["state"]],
                r["asn"],
                r["message"],
                r["created"],
            ]
            for r in rows
        ]
    )
    raw = spreadsheet_io.create_xlsx(headers, values)
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(raw)) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for entry in source.infolist():
            body = source.read(entry.filename)
            if entry.filename == "xl/workbook.xml":
                body = body.replace(b"Dame BF Export", b"Arriving")
            target.writestr(entry.filename, body)
    return {
        "filename": "Arriving-template.xlsx" if template else "Arriving.xlsx",
        "content": base64.b64encode(out.getvalue()).decode("ascii"),
    }
