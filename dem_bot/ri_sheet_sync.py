"""Reconcile RI identities with editable Sheet rows without overwriting user cells.

Identity markers live in cell notes on the tracking-number cell. Notes travel
with the cell when rows are sorted; no business columns are added or renamed.
Legacy rows acquire a marker only after a unique exact-content match.
"""

import re
from collections import Counter, defaultdict

from .ri_filter import RiFilterError
from .ri_sheet_records import FIELDS, cell, columns, fingerprint, sheet_index, source_key

MARKER = re.compile(r"(?m)^DEM_RI_V1:([0-9a-f]{64}):([0-9a-f]{64})$")


def column_letter(index):
    result = ""
    while index >= 0:
        index, rest = divmod(index, 26)
        result = chr(65 + rest) + result
        index -= 1
    return result


def read_notes(get, session, base, title, column, row_count):
    area = "'" + title.replace("'", "''") + "'!" + column_letter(column)
    payload = get(session, base, ranges=f"{area}2:{column_letter(column)}{max(2, row_count)}",
                  fields="sheets.data(startRow,rowData.values.note)")
    result = {}
    for sheet in payload.get("sheets", []):
        for block in sheet.get("data", []):
            for offset, row in enumerate(block.get("rowData", [])):
                values = row.get("values", [])
                if values and values[0].get("note"):
                    result[block.get("startRow", 1) + offset + 1] = values[0]["note"]
    return result


def note_request(sheet_id, column, record, old_note=""):
    marker = f"DEM_RI_V1:{record['source_key']}:{record['fingerprint']}"
    note = MARKER.sub("", old_note).rstrip()
    note = (note + "\n" if note else "") + marker
    return {"updateCells": {
        "start": {"sheetId": sheet_id, "rowIndex": record["row"] - 1, "columnIndex": column},
        "rows": [{"values": [{"note": note}]}], "fields": "note",
    }}


def plan_sync(source_headers, source_rows, headers, mapped, site, title,
              sheet_rows, last_row, known, notes, restore=False):
    """Return accepted rows plus per-record conflicts; never infer identity from row position."""
    source_rows, mapped = list(source_rows), list(mapped)
    if len(source_rows) != len(mapped):
        raise RiFilterError("Số dòng nguồn RI và ánh xạ không khớp.")
    indexes = columns(headers, FIELDS)
    signatures = sheet_index(headers, sheet_rows)
    markers, row_owners = defaultdict(list), {}
    for row, note in notes.items():
        found = MARKER.findall(note)
        for key, signature in found:
            markers[key].append((row, signature))
        if len(found) == 1:
            row_owners[row] = found[0][0]
        elif found:
            row_owners[row] = "ambiguous"
    keys = [source_key(source_headers, row, site) for row in source_rows]
    counts = Counter(keys)
    targets = [fingerprint(headers, row) for row in mapped]
    target_counts = Counter(targets)
    pair_rows = defaultdict(list)
    for n, row in enumerate(sheet_rows[1:], 2):
        pair_rows[(cell(row, indexes, "lm tracking number").upper(),
                   cell(row, indexes, "sku").upper())].append(n)
    # Exact legacy matches establish ownership before resolving missing siblings.
    for key, record in known.items():
        matches = signatures.get(record["fingerprint"], [])
        if record["title"] == title and len(matches) == 1:
            row_owners.setdefault(matches[0], key)
    planned, issues = [], []
    next_row = last_row + 1
    for source, target, key, signature in zip(source_rows, mapped, keys, targets):
        pair = (cell(target, indexes, "lm tracking number").upper(), cell(target, indexes, "sku").upper())
        def reject(reason):
            issues.append({"tracking": pair[0], "sku": pair[1], "reason": reason, "title": title})
        if key is None or signature is None or counts[key] != 1:
            reject("Thiếu hoặc trùng định danh RI trong báo cáo")
            continue
        previous = known.get(key)
        identity = markers.get(key, [])
        if len(identity) > 1:
            reject("Mã bản ghi bị sao chép trên nhiều dòng Sheet")
            continue
        if previous and previous["title"] != title:
            reject("Bản ghi đã thuộc tab khác; cần đối chiếu trước khi chuyển")
            continue
        if identity:
            row_number, original_signature = identity[0]
            if row_owners.get(row_number) != key or row_number > len(sheet_rows):
                reject("Ghi chú định danh không hợp lệ")
                continue
            if original_signature != signature:
                reject("Nguồn RI đã đổi; giữ nguyên chỉnh sửa Sheet, cần đối chiếu")
                continue
            # Preserve all user edits. Edited rows are excluded from Rack preparation.
            current = sheet_rows[row_number - 1]
            unchanged = row_number in signatures.get(signature, [])
            record = dict(source_key=key, fingerprint=signature, title=title, row=row_number,
                          preserve_edits=not unchanged, marked=True)
            planned.append((source, current, record, False))
            continue
        if previous and previous["fingerprint"] != signature:
            reject("Nguồn RI khác lần ghi trước; chưa tự ghi đè")
            continue
        matches = signatures.get(signature, [])
        if len(matches) > 1 or target_counts[signature] > 1:
            reject("Nhiều bản ghi cùng nội dung; chưa liên kết dòng cũ")
            continue
        if matches:
            row_number = matches[0]
            if row_owners.get(row_number, key) != key:
                reject("Dòng Sheet đã thuộc bản ghi RI khác")
                continue
            row_owners[row_number] = key
            record = dict(source_key=key, fingerprint=signature, title=title, row=row_number)
            planned.append((source, sheet_rows[row_number - 1], record, False))
            continue
        if any(n not in row_owners or row_owners[n] == key for n in pair_rows[pair]):
            reject("Có dòng cùng vận đơn/SKU nhưng khác nội dung; giữ nguyên để đối chiếu")
            continue
        if previous and not restore:
            reject("Dòng đã xóa; dùng nhập lại sheet với Done cụ thể để khôi phục")
            continue
        record = dict(source_key=key, fingerprint=signature, title=title, row=next_row,
                      restored=bool(previous))
        next_row += 1
        planned.append((source, target, record, True))
    return planned, issues
