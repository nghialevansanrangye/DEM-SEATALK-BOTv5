"""CSV/XLSX codecs and positional Cell List validation, independent of HTTP/SQLite."""

from .config import SITES as SITE_SET

import csv
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from html import escape

M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def col_index(a1):
    m = re.match(r"([A-Z]+)", a1.upper())
    if not m:
        return None
    n = 0
    for letter in m.group(1):
        n = n * 26 + ord(letter) - 64
    return n - 1


def read_csv(content, max_rows=50000):
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("CSV không phải UTF-8. Hãy xuất lại CSV UTF-8 từ website.")
    if not text.strip():
        return []
    sample = text[:15000]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        delimiter = (
            "\t" if "\t" in text.splitlines()[0] else (";" if ";" in text.splitlines()[0] else ",")
        )
    rows = []
    for row in csv.reader(io.StringIO(text), delimiter=delimiter):
        if any(str(x).strip() for x in row):
            rows.append(row)
            if len(rows) > max_rows:
                raise ValueError(
                    f"File vượt giới hạn {max_rows:,} dòng. Cần triển khai nhập theo lô."
                )
    return rows


def xlsx_sheet_names(z):
    workbook = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    targets = {r.attrib["Id"]: r.attrib["Target"] for r in rels}
    available = set(z.namelist())
    out = []
    for sh in workbook.findall(".//" + M + "sheet"):
        rel_id = sh.attrib.get(R + "id")
        raw = targets.get(rel_id, "")
        path = raw.lstrip("/") if raw.startswith("/") else "xl/" + raw.lstrip("/")
        if path not in available and raw.startswith("xl/"):
            path = raw
        if path in available:
            out.append((sh.attrib["name"], path))
    return out


def read_xlsx(content, requested_sheet=None, max_rows=50000):
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        if sum(info.file_size for info in z.infolist()) > 250 * 1024 * 1024:
            raise ValueError("Excel giải nén quá lớn. Hãy chia dữ liệu thành các phần nhỏ.")
        paths = xlsx_sheet_names(z)
        if not paths:
            raise ValueError("Không tìm thấy worksheet trong Excel.")
        match = next(
            ((n, p) for n, p in paths if requested_sheet and n.lower() == requested_sheet.lower()),
            None,
        )
        # A copied DEM workbook: prefer input BF for the product catalog
        if not match and not requested_sheet:
            match = next(((n, p) for n, p in paths if n.lower() == "input bf"), None)
        name, path = match or paths[0]
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            with z.open("xl/sharedStrings.xml") as f:
                # XML shared strings can have rich-text runs.
                root = ET.parse(f).getroot()
                strings = [
                    "".join(t.text or "" for t in si.iter(M + "t")) for si in root.findall(M + "si")
                ]
        rows = []
        with z.open(path) as f:
            # Stream row elements rather than loading entire worksheet into memory.
            context = ET.iterparse(f, events=("start", "end"))
            for event, element in context:
                if event != "end" or element.tag != M + "row":
                    continue
                output = []
                for c in element.findall(M + "c"):
                    idx = col_index(c.attrib.get("r", ""))
                    if idx is None or idx > 500:
                        continue
                    if idx >= len(output):
                        output.extend([""] * (idx - len(output) + 1))
                    v = c.find(M + "v")
                    t = c.attrib.get("t")
                    if t == "s" and v is not None and v.text is not None:
                        try:
                            value = strings[int(v.text)]
                        except (IndexError, ValueError):
                            value = ""
                    elif t == "inlineStr":
                        inline = c.find(M + "is")
                        value = (
                            "".join(x.text or "" for x in inline.iter(M + "t"))
                            if inline is not None
                            else ""
                        )
                    else:
                        value = v.text if v is not None and v.text is not None else ""
                    output[idx] = value
                if any(str(x).strip() for x in output):
                    rows.append(output)
                element.clear()
                if len(rows) > max_rows:
                    raise ValueError(
                        f"File vượt giới hạn {max_rows:,} dòng. Cần triển khai nhập theo lô."
                    )
        return {"sheet": name, "available_sheets": [n for n, p in paths], "rows": rows}


def read_cell_list_xlsx(content, site):
    """Read a monthly Cell list.26 as a positional grid; never infer one header row.

    Supports a complete DEM workbook (select Cell list.26) or a workbook with
    exactly one sheet (including the default Sheet1 name). Preserves blank rows.
    """
    if site not in SITE_SET:
        raise ValueError("Chọn kho VNDL hoặc VNDB trước khi tải Cell List.")
    try:
        z = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise ValueError("File không phải Excel .xlsx hợp lệ.")
    with z:
        fileinfos = z.infolist()
        if len(fileinfos) > 5000 or sum(x.file_size for x in fileinfos) > 100 * 1024 * 1024:
            raise ValueError("File Excel vượt giới hạn giải nén an toàn.")
        sheets = xlsx_sheet_names(z)
        if not sheets:
            raise ValueError("Không tìm thấy sheet trong file Excel.")
        selected = next(
            (
                (name, path)
                for name, path in sheets
                if re.sub(r"[^a-z0-9]", "", name.lower()) == "celllist26"
            ),
            None,
        )
        if selected is None:
            if len(sheets) == 1:
                selected = sheets[0]
            else:
                raise ValueError(
                    "File có nhiều sheet nhưng thiếu tab Cell list.26. Hãy tải đúng tab hoặc xuất riêng Cell List."
                )
        name, path = selected
        if z.getinfo(path).file_size > 80 * 1024 * 1024:
            raise ValueError("Sheet Cell List quá lớn.")
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            if z.getinfo("xl/sharedStrings.xml").file_size > 30 * 1024 * 1024:
                raise ValueError("File chứa quá nhiều chuỗi văn bản.")
            with z.open("xl/sharedStrings.xml") as f:
                root = ET.parse(f).getroot()
            strings = [
                "".join(t.text or "" for t in si.iter(M + "t")) for si in root.findall(M + "si")
            ]
        rows = []
        with z.open(path) as f:
            for event, element in ET.iterparse(f, events=("end",)):
                if element.tag != M + "row":
                    continue
                rnum = int(element.attrib.get("r", str(len(rows) + 1)))
                if rnum <= len(rows) or rnum > 10000:
                    raise ValueError("Dòng Cell List không hợp lệ hoặc quá 10.000 dòng.")
                while len(rows) < rnum - 1:
                    rows.append([])
                values = []
                for c in element.findall(M + "c"):
                    index = col_index(c.attrib.get("r", ""))
                    if index is None or index >= 52:
                        continue
                    if index >= len(values):
                        values.extend([""] * (index + 1 - len(values)))
                    v = c.find(M + "v")
                    typ = c.attrib.get("t")
                    if typ == "s" and v is not None and v.text is not None:
                        try:
                            value = strings[int(v.text)]
                        except (ValueError, IndexError):
                            value = ""
                    elif typ == "inlineStr":
                        inline = c.find(M + "is")
                        value = (
                            "".join(x.text or "" for x in inline.iter(M + "t"))
                            if inline is not None
                            else ""
                        )
                    else:
                        value = v.text if v is not None and v.text is not None else ""
                    values[index] = value
                rows.append(values)
                element.clear()
        # Keep internal empty rows and columns, trim only empty tail rows.
        while rows and not any(str(v).strip() for v in rows[-1]):
            rows.pop()
        width = max(map(len, rows), default=0)
        if len(rows) < 3 or width < 20 or width > 52:
            raise ValueError(
                "Cell List không đúng cấu trúc: cần bảng nhiều nhóm, ít nhất 20 cột và 3 dòng."
            )
        if not any(str(cell).strip().lower() == "location" for row in rows[:12] for cell in row):
            raise ValueError("Thiếu nhãn Location trong phần tiêu đề Cell List.")
        if len(rows) * width > 300000:
            raise ValueError("Cell List chứa quá nhiều ô; hãy xuất đúng tab Cell list.26.")
        matrix = [[str(c) for c in row] + [""] * (width - len(row)) for row in rows]
        matched, other = 0, 0
        opponent = "VNDB" if site == "VNDL" else "VNDL"
        for row in matrix[:500]:
            for col in (0, 4, 9, 15):
                if col < len(row):
                    code = row[col].strip().upper()
                    if code.startswith(site + "-"):
                        matched += 1
                    elif code.startswith(opponent + "-"):
                        other += 1
        if other > matched:
            raise ValueError(
                "Cell List có nhiều mã của "
                + opponent
                + " nhưng bạn đang chọn "
                + site
                + ". Vui lòng chọn đúng kho."
            )
        # The original Y2 formulas read P27:P36. Validate these exact slots.
        for rnum in range(27, 37):
            value = (
                matrix[rnum - 1][15].strip()
                if rnum <= len(matrix) and len(matrix[rnum - 1]) > 15
                else ""
            )
            if not value.upper().startswith(site + "-"):
                raise ValueError(
                    "Cell List thiếu mã "
                    + site
                    + " hợp lệ ở P"
                    + str(rnum)
                    + ". Hãy kiểm tra bố cục trước khi áp dụng."
                )
        # Exclude Missing blocks without shifting the positional Damage references.
        if any(row[9].strip().lower() == "missing" for row in matrix[:12] if len(row) > 9):
            for row in matrix:
                row[9:14] = [""] * 5
        in_missing = False
        for row in matrix:
            heading = row[15].strip().lower()
            if heading == "missing":
                in_missing = True
            elif heading in ("not dem", "damage after outbound", "damage before outbound"):
                in_missing = False
            if in_missing:
                row[15:22] = [""] * 7
        return {"sheet": name, "rows": matrix, "width": width, "row_count": len(matrix)}


def sheet_xml(headers, rows):
    def excel_col(index):
        s = ""
        n = index + 1
        while n:
            n, k = divmod(n - 1, 26)
            s = chr(65 + k) + s
        return s

    parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>',
        '<cols><col min="1" max="43" width="18" customWidth="1"/></cols><sheetData>',
    ]

    def row_xml(items, rnum, header=False):
        v = ['<row r="%d">' % rnum]
        for j, x in enumerate(items):
            text = str(x if x is not None else "")
            # Store codes as text to prevent rounding and formula injection.
            v.append(
                '<c r="%s%d" t="inlineStr"%s><is><t xml:space="preserve">%s</t></is></c>'
                % (excel_col(j), rnum, ' s="1"' if header else "", escape(text, quote=False))
            )
        v.append("</row>")
        return "".join(v)

    parts.append(row_xml(headers, 1, True))
    for i, row in enumerate(rows, 2):
        parts.append(row_xml(row[: len(headers)] + [""] * max(0, len(headers) - len(row)), i))
    parts.append('</sheetData><autoFilter ref="A1:AQ%d"/></worksheet>' % (1 + len(rows)))
    return "".join(parts).encode("utf-8")


def create_xlsx(headers, rows):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "[Content_Types].xml",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>""",
        )
        z.writestr(
            "_rels/.rels",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>""",
        )
        z.writestr(
            "xl/workbook.xml",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Dame BF Export" sheetId="1" r:id="rId1"/></sheets></workbook>""",
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>""",
        )
        z.writestr(
            "xl/styles.xml",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><color rgb="FFFFFFFF"/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF163C52"/><bgColor indexed="64"/></patternFill></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="1" borderId="0" xfId="0" applyFont="1" applyFill="1"/></cellXfs></styleSheet>""",
        )
        z.writestr("xl/worksheets/sheet1.xml", sheet_xml(headers, rows))
    return out.getvalue()
