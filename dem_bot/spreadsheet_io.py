"""Bounded XLSX worksheet reader for the public Google Sheets adapter."""

import io
import re
import xml.etree.ElementTree as ET
import zipfile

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


def xlsx_sheet_names(z):
    if sum(info.file_size for info in z.infolist()) > 250 * 1024 * 1024:
        raise ValueError("Excel giải nén quá lớn. Hãy chia dữ liệu thành các phần nhỏ.")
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
        if not raw or path not in available:
            raise ValueError("Workbook có worksheet thiếu dữ liệu.")
        out.append((sh.attrib["name"], path))
    return out


def read_xlsx(content, requested_sheet=None, max_rows=50000, row_consumer=None):
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        paths = xlsx_sheet_names(z)
        if not paths:
            raise ValueError("Không tìm thấy worksheet trong Excel.")
        match = next(
            ((n, p) for n, p in paths if requested_sheet and n.lower() == requested_sheet.lower()),
            None,
        )
        if requested_sheet and match is None:
            raise ValueError("Không tìm thấy worksheet đã chọn trong Excel.")
        name, path = match or paths[0]
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            with z.open("xl/sharedStrings.xml") as f:
                # XML shared strings can have rich-text runs.
                context = ET.iterparse(f, events=("start", "end"))
                _, root = next(context)
                for event, element in context:
                    if event == "end" and element.tag == M + "si":
                        strings.append("".join(t.text or "" for t in element.iter(M + "t")))
                        root.remove(element)
                        element.clear()
        properties = ET.fromstring(z.read("xl/workbook.xml")).find(M + "workbookPr")
        date_1904 = properties is not None and properties.get("date1904") in ("1", "true")
        rows = []
        row_count = 0
        with z.open(path) as f:
            # Stream row elements rather than loading entire worksheet into memory.
            context = ET.iterparse(f, events=("start", "end"))
            sheet_data = None
            for event, element in context:
                if event == "start" and element.tag == M + "sheetData":
                    sheet_data = element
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
                            index = int(v.text)
                            if not 0 <= index < len(strings):
                                raise ValueError()
                            value = strings[index]
                        except (IndexError, ValueError):
                            raise ValueError(
                                "Excel có tham chiếu chuỗi không hợp lệ; chưa đọc dữ liệu."
                            ) from None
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
                    row_count += 1
                    if row_count > max_rows:
                        raise ValueError(f"File vượt giới hạn {max_rows:,} dòng.")
                    if row_consumer is None:
                        rows.append(output)
                    else:
                        row_consumer(output, date_1904)
                element.clear()
                if sheet_data is not None:
                    sheet_data.remove(element)
                if len(rows) > max_rows:
                    raise ValueError(
                        f"File vượt giới hạn {max_rows:,} dòng. Cần triển khai nhập theo lô."
                    )
        properties = ET.fromstring(z.read("xl/workbook.xml")).find(M + "workbookPr")
        date_1904 = properties is not None and properties.get("date1904") in ("1", "true")
        return {
            "sheet": name,
            "available_sheets": [n for n, p in paths],
            "rows": rows,
            "date_1904": date_1904,
        }
