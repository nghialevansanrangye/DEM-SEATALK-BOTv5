"""Pure Excel report transformation; no authentication, file writes or Gmail calls."""

import io
import math
import re
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime
from .mail_types import MailReportError
from .spreadsheet_io import xlsx_sheet_names

MAX_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def _normalize_tracking_code(value, column, row_number):
    code = "".join(
        character
        for character in str(value)
        if not character.isspace() and unicodedata.category(character) != "Cf"
    )
    if len(code) > 512:
        raise MailReportError(f"Mã tracking tại ô {column}{row_number} vượt giới hạn 512 ký tự.")
    if any(unicodedata.category(character).startswith("C") for character in code):
        raise MailReportError(
            f"Mã tracking tại ô {column}{row_number} chứa ký tự điều khiển không hợp lệ."
        )
    return code


def _parse_order_total(value):
    if isinstance(value, bool):
        raise MailReportError("Tổng số đơn tại ô Q15 phải là số nguyên không âm.")
    if isinstance(value, int):
        total = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        total = int(value)
    elif isinstance(value, str):
        formatted = value.strip()
        if re.fullmatch(r"\d{1,3}(?:[,. \u00a0]\d{3})+|\d+", formatted):
            total = int(re.sub(r"[,. \u00a0]", "", formatted))
        else:
            raise MailReportError("Tổng số đơn tại ô Q15 phải là số nguyên không âm.")
    else:
        raise MailReportError("Tổng số đơn tại ô Q15 phải là số nguyên không âm.")
    if total < 0:
        raise MailReportError("Tổng số đơn tại ô Q15 phải là số nguyên không âm.")
    return total


def _compact_entries(entries):
    """Keep each tracking code once, in its first warehouse, without column gaps."""
    seen = set()
    columns: list[list[str]] = [[], []]
    for row_number, pair in enumerate(entries, start=16):
        for index, value in enumerate(pair):
            code = _normalize_tracking_code(value, ("F", "J")[index], row_number)
            if code and code not in seen:
                seen.add(code)
                columns[index].append(code)
    return [
        tuple(column[index] if index < len(column) else "" for column in columns)
        for index in range(max(map(len, columns)))
    ]


def _column_index(reference):
    match = re.match(r"[A-Z]+", reference)
    if not match:
        return -1
    index = 0
    for character in match.group():
        index = index * 26 + ord(character) - 64
    return index - 1


def _shared_strings(archive):
    if "xl/sharedStrings.xml" not in archive.namelist():
        return []
    root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
    return [
        "".join(node.text or "" for node in item.iter(M + "t")) for item in root.findall(M + "si")
    ]


def _cell_text(cell, shared):
    if cell is None:
        return ""
    if cell.attrib.get("t") == "inlineStr":
        inline = cell.find(M + "is")
        return (
            "".join(node.text or "" for node in inline.iter(M + "t")) if inline is not None else ""
        )
    value = cell.find(M + "v")
    if value is None or value.text is None:
        return ""
    if cell.attrib.get("t") == "s":
        try:
            return shared[int(value.text)]
        except (ValueError, IndexError):
            return ""
    return value.text


def _cells_by_column(row):
    return {
        _column_index(cell.attrib.get("r", "")): cell
        for cell in row.findall(M + "c")
        if _column_index(cell.attrib.get("r", "")) >= 0
    }


def _set_cell(cell, value, inline=True):
    for child in list(cell):
        if child.tag in (M + "f", M + "v", M + "is"):
            cell.remove(child)
    cell.attrib.pop("t", None)
    if value is None:
        return
    if inline:
        cell.set("t", "inlineStr")
        inline_node = ET.SubElement(cell, M + "is")
        text_node = ET.SubElement(inline_node, M + "t")
        text_node.set(XML_SPACE, "preserve")
        text_node.text = str(value)
    else:
        ET.SubElement(cell, M + "v").text = str(value)


def _update_cached_formula(cell, value, formula=None):
    formula_node = cell.find(M + "f")
    if formula_node is None:
        raise MailReportError("Không tìm thấy công thức tổng trên file mẫu Excel.")
    if formula:
        formula_node.text = formula
    value_node = cell.find(M + "v")
    if value_node is None:
        value_node = ET.SubElement(cell, M + "v")
    value_node.text = str(value)


def _update_template_date(rows, shared, today):
    for row in rows:
        cells = _cells_by_column(row)
        has_date_label = any(
            "ngày" in _cell_text(cell, shared).casefold()
            and "date" in _cell_text(cell, shared).casefold()
            for cell in cells.values()
        )
        if not has_date_label:
            continue
        for cell in cells.values():
            formula = cell.find(M + "f")
            if formula is not None and (formula.text or "").strip().casefold() == "today()":
                excel_serial = (today - datetime(1899, 12, 30).date()).days
                _update_cached_formula(cell, excel_serial, "TODAY()")
                return
        raise MailReportError("Không tìm thấy công thức TODAY() tại ô ngày trên file mẫu Excel.")
    raise MailReportError("Không tìm thấy trường Ngày (Date) trên file mẫu Excel.")


def _fill_workbook(content, entries, today=None):
    entries = _compact_entries(entries)
    today = today or datetime.now().date()
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            infos = archive.infolist()
            if len(infos) > 5000 or sum(item.file_size for item in infos) > MAX_UNCOMPRESSED_BYTES:
                raise MailReportError("File mẫu Excel giải nén vượt giới hạn an toàn.")
            sheets = xlsx_sheet_names(archive)
            shared = _shared_strings(archive)
            chosen = None
            for name, path in sheets:
                root = ET.fromstring(archive.read(path))
                for row in root.findall(".//" + M + "sheetData/" + M + "row"):
                    cells = _cells_by_column(row)
                    left = _cell_text(cells.get(2), shared).casefold()
                    right = _cell_text(cells.get(3), shared).casefold()
                    if "vndb" in left and "vndl" in right:
                        chosen = (name, path, root, row, cells)
                        break
                if chosen:
                    break
            if chosen is None:
                raise MailReportError("Không tìm thấy hàng tiêu đề VNDB/VNDL trong file mẫu Excel.")
            _, sheet_path, root, header, _header_cells = chosen
            header_row = int(header.attrib["r"])
            rows = root.findall(".//" + M + "sheetData/" + M + "row")
            rows_by_number = {int(row.attrib["r"]): row for row in rows}
            _update_template_date(rows, shared, today)
            total_row = rows_by_number.get(header_row + 1)
            total_cells = _cells_by_column(total_row) if total_row is not None else {}
            first_data_row = header_row + 2
            if "tổng cộng" not in _cell_text(total_cells.get(0), shared).casefold():
                first_data_row = header_row + 1
            if first_data_row not in rows_by_number:
                raise MailReportError("File mẫu Excel thiếu các dòng dữ liệu định dạng.")
            final_row = max(rows_by_number)
            if first_data_row + len(entries) - 1 > final_row:
                raise MailReportError("Số dòng Google Sheets vượt sức chứa của file mẫu Excel.")
            prototype = _cells_by_column(rows_by_number[first_data_row])
            sheet_data = root.find(".//" + M + "sheetData")
            if sheet_data is None:
                raise MailReportError("File mẫu Excel không có vùng dữ liệu worksheet.")

            def ensure_cell(row, column):
                cells = _cells_by_column(row)
                cell = cells.get(column)
                if cell is None:
                    reference = f"{chr(65 + column)}{row.attrib['r']}"
                    attributes = {"r": reference}
                    sample = prototype.get(column)
                    if sample is not None and sample.get("s") is not None:
                        attributes["s"] = sample.get("s")
                    cell = ET.Element(M + "c", attributes)
                    row.append(cell)
                    row[:] = sorted(
                        row,
                        key=lambda item: _column_index(item.attrib.get("r", "A1")),
                    )
                return cell

            for row_number in range(first_data_row, final_row + 1):
                row = rows_by_number[row_number]
                _set_cell(ensure_cell(row, 0), None)
                _set_cell(ensure_cell(row, 2), None)
                _set_cell(ensure_cell(row, 3), None)
            for offset, (vndb, vndl) in enumerate(entries):
                row = rows_by_number[first_data_row + offset]
                _set_cell(ensure_cell(row, 0), offset + 1, inline=False)
                _set_cell(ensure_cell(row, 2), vndb or None)
                _set_cell(ensure_cell(row, 3), vndl or None)

            summary_row = rows_by_number.get(header_row + 1)
            if summary_row is not None:
                vndb_count = sum(bool(vndb) for vndb, _ in entries)
                vndl_count = sum(bool(vndl) for _, vndl in entries)
                _update_cached_formula(ensure_cell(summary_row, 2), vndb_count)
                _update_cached_formula(
                    ensure_cell(summary_row, 3),
                    vndl_count,
                    "COUNTA(D17:D1048576)",
                )
                _update_cached_formula(ensure_cell(summary_row, 5), vndb_count + vndl_count)

            workbook_path = "xl/workbook.xml"
            workbook = ET.fromstring(archive.read(workbook_path))
            calc_pr = workbook.find(M + "calcPr")
            if calc_pr is None:
                calc_pr = ET.SubElement(workbook, M + "calcPr")
            calc_pr.set("calcMode", "auto")
            calc_pr.set("fullCalcOnLoad", "1")
            calc_pr.set("forceFullCalc", "1")
            updated_sheet = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            updated_workbook = ET.tostring(workbook, encoding="utf-8", xml_declaration=True)
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as result:
                for info in infos:
                    if info.filename == sheet_path:
                        data = updated_sheet
                    elif info.filename == workbook_path:
                        data = updated_workbook
                    else:
                        data = archive.read(info.filename)
                    result.writestr(info, data)
            return (
                output.getvalue(),
                len(entries),
                sum(bool(a) for a, _ in entries),
                sum(bool(b) for _, b in entries),
            )
    except MailReportError:
        raise
    except Exception:
        raise MailReportError("Không đọc hoặc cập nhật được file mẫu Excel.") from None
