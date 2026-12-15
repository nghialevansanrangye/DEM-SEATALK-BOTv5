"""Append mapped RI rows to the two fixed Damage After tabs."""

import hashlib
import json
import re
import time
import unicodedata
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote

from .ri_filter import RiFilterError, read_filtered
from .ri_sheet_mapping import map_to_sheet
from .source_settings import sheet_id as configured_sheet_id
from .ri_location import apply_locations, missing_location
from .ri_sheet_sync import plan_sync, read_notes, note_request
from .ri_import_store import committed_records, save_receipt

WRITE_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
TABS = {
    "VNDL": (807231369, "SURPLUS - VNDL Damage After"),
    "VNDB": (268903609, "SURPLUS - VNDB Damage After"),
}
MISSING_TABS = {
    "VNDL": (610641015, "SURPLUS - VNDL Missing After"),
    "VNDB": (1477393123, "SURPLUS - VNDB Missing After"),
}


def split_missing(filtered):
    indexes = [
        i
        for i, h in enumerate(filtered.headers)
        if " ".join(str(h).split()).casefold() == "qc remark"
    ]
    if len(indexes) > 1:
        raise RiFilterError("File RI có cột QC Remark trùng; chưa ghi Sheet.")
    damage, missing = [], []
    for row in filtered.rows:
        remark = str(row[indexes[0]] or "") if indexes and indexes[0] < len(row) else ""
        remark = " ".join(unicodedata.normalize("NFC", remark).upper().split())
        is_missing = re.search(r"\bMẤT XÁC\b", remark)
        (missing if is_missing else damage).append(row)
    return [
        (kind, replace(filtered, rows=rows))
        for kind, rows in (("damage", damage), ("missing", missing))
        if rows
    ]


def summarize(headers, rows):
    qty_index, sku_index = headers.index("WMS Qty"), headers.index("Sku")
    total, skus = Decimal(0), set()
    for row in rows:
        sku = str(row[sku_index]).strip()
        if sku:
            skus.add(sku)
        value = row[qty_index]
        if value == "" or value is None:
            continue
        try:
            qty = Decimal(str(value))
        except InvalidOperation:
            raise RiFilterError("Received Qty không phải số; chưa ghi Sheet.") from None
        if not qty.is_finite():
            raise RiFilterError("Received Qty không hợp lệ; chưa ghi Sheet.")
        total += qty
    return {"wms_qty": format(total, "f"), "sku_count": len(skus)}


def open_session(data_dir):
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import AuthorizedSession

    token = Path(data_dir) / "google-sheet-write-token.json"
    if not token.exists():
        raise RiFilterError(
            "Chưa cấp quyền ghi Sheet. Chạy scripts/setup_ri_sheet.py một lần trên máy bot."
        )
    return AuthorizedSession(Credentials.from_authorized_user_file(str(token), scopes=WRITE_SCOPES))


def _get(session, url, **params):
    for attempt in range(3):
        response = session.get(url, params=params, timeout=30)
        if response.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
            break
        time.sleep(2**attempt)
    if response.status_code != 200:
        code = response.status_code
        if code == 429:
            detail = "Google giới hạn lượt đọc tạm thời; chưa submit, thử lại sau một phút."
        elif code in (401, 403):
            detail = "Kiểm tra quyền Google đã cấp."
        elif code == 404:
            detail = "Không tìm thấy Sheet; kiểm tra cấu hình Sheet."
        else:
            detail = "Google chưa trả dữ liệu hợp lệ; chưa submit."
        raise RiFilterError(f"Không đọc được Sheet (HTTP {code}). {detail}")
    return response.json()


def _template_alignments(session, base, title):
    """Read only alignment from the first data row, never the header style."""
    result = _get(
        session,
        base,
        ranges="'" + title.replace("'", "''") + "'!A2:AV2",
        fields="sheets.data.rowData.values.effectiveFormat(horizontalAlignment,verticalAlignment)",
    )
    sheets = result.get("sheets", [])
    data = sheets[0].get("data", []) if sheets else []
    rows = data[0].get("rowData", []) if data else []
    cells = rows[0].get("values", []) if rows else []
    return [
        {
            key: value
            for key, value in cell.get("effectiveFormat", {}).items()
            if key in ("horizontalAlignment", "verticalAlignment")
        }
        for cell in cells
    ]


def append_report(data_dir, site, content, done_date=None, return_3pl=None, filters=None, restore=False, preview=False):
    if restore and not (filters or {}).get("done"):
        raise RiFilterError("Nhập lại cần bộ lọc Done=dd/mm/yyyy cụ thể.")
    options = {"done_date": done_date}
    if return_3pl:
        options["return_3pl"] = return_3pl
    if filters is not None:
        options["filters"] = filters
    filtered = read_filtered(content, site, **options)
    workbook_id = configured_sheet_id(data_dir)
    sheet_id, title = TABS[site]
    link = f"https://docs.google.com/spreadsheets/d/{workbook_id}/edit#gid={sheet_id}"
    if not filtered.rows:
        return {"count": 0, "link": link, "wms_qty": "0", "sku_count": 0}
    # Different requested dates from the same export are independent writes.
    digest = hashlib.sha256(
        workbook_id.encode("utf-8")
        + b"\0"
        + content
        + (b"\0done-date:" + done_date.encode("ascii") if done_date is not None else b"")
        + (b"\0return-3pl:" + return_3pl.encode("ascii") if return_3pl is not None else b"")
        + (
            b"\0damage-filters:"
            + json.dumps({**filters, "quality": "damage"}, sort_keys=True).encode("utf-8")
            if filters is not None
            else b""
        )
    ).hexdigest()
    journal = Path(data_dir) / "ri-reports" / f"written-{site}-{digest}.json"
    known = committed_records(journal.parent, site, workbook_id)
    if journal.exists():
        saved = json.loads(journal.read_text(encoding="utf-8"))
        if saved.get("state") != "done":
            raise RiFilterError(
                "Lượt ghi Sheet trước chưa xác nhận; cần kiểm tra Sheet trước khi ghi lại để tránh trùng."
            )
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + workbook_id
    with open_session(data_dir) as session:
        metadata = _get(session, base, fields="sheets.properties")
        requests, destinations, all_skus = [], [], set()
        putaway_rows, import_records = [], []
        conflicts, markers = [], []
        appended_count, existing_count = 0, 0
        total_qty = Decimal(0)
        for kind, subset in split_missing(filtered):
            sheet_id, title = (MISSING_TABS if kind == "missing" else TABS)[site]
            link = f"https://docs.google.com/spreadsheets/d/{workbook_id}/edit#gid={sheet_id}"
            props = next(
                (
                    x["properties"]
                    for x in metadata["sheets"]
                    if x["properties"]["sheetId"] == sheet_id
                ),
                None,
            )
            if not props or props["title"] != title:
                raise RiFilterError("Tên hoặc mã tab Sheet đã đổi; chưa ghi dữ liệu.")
            area = "'" + title + "'!A1:AV" + str(props["gridProperties"]["rowCount"])
            rows = _get(
                session, base + "/values/" + quote(area, safe=""), valueRenderOption="FORMULA"
            ).get("values", [])
            if not rows or any(
                h not in rows[0]
                for h in (
                    "LM Tracking Number",
                    "Sku",
                    "WMS Qty",
                    "Actual Qty",
                    "Retail Model",
                    "Value left (%)",
                    "Damage ratio",
                )
            ):
                raise RiFilterError("Tiêu đề Sheet không đúng mẫu; chưa ghi dữ liệu.")
            formula_cols = {c for c, v in enumerate(rows[0]) if str(v).startswith("=")}
            last = max(
                i + 1
                for i, row in enumerate(rows)
                if any(v != "" for c, v in enumerate(row) if c not in formula_cols)
            )
            mapped = map_to_sheet(subset, rows[0], site=site)
            if kind == "missing":
                if "Location_id" not in rows[0]:
                    raise RiFilterError("Tab Missing thiếu Location_id; chưa ghi Sheet.")
                cells = []
                if site != "VNDL":
                    cell_area = f"'{site} - Cell list.26'!A:AV"
                    cells = _get(
                        session,
                        base + "/values/" + quote(cell_area, safe=""),
                        valueRenderOption="FORMATTED_VALUE",
                    ).get("values", [])
                loc = missing_location(cells, site)
                for row in mapped:
                    row[rows[0].index("Location_id")] = loc
                    if "Type" in rows[0]:
                        row[rows[0].index("Type")] = "MẤT XÁC"
                    if "DEM type" in rows[0]:
                        row[rows[0].index("DEM type")] = "Missing"
            elif "Location_id" in rows[0]:
                cell_area = f"'{site} - Cell list.26'!P:U"
                cell_rows = _get(
                    session,
                    base + "/values/" + quote(cell_area, safe=""),
                    valueRenderOption="FORMATTED_VALUE",
                ).get("values", [])
                if not cell_rows:
                    raise RiFilterError(
                        "Không đọc được bảng Location trong Cell list; chưa ghi Sheet."
                    )
                apply_locations(subset, rows[0], mapped, cell_rows, site)
            identity_column = rows[0].index("LM Tracking Number")
            notes = read_notes(_get, session, base, title, identity_column, props["gridProperties"]["rowCount"])
            planned, issues = plan_sync(
                subset.headers, subset.rows, rows[0], mapped, site, title, rows, last, known,
                notes, restore=restore,
            )
            conflicts.extend(issues)
            for _source, _target, record, is_new in planned:
                if not record.get("marked"):
                    markers.append(note_request(sheet_id, identity_column, record, notes.get(record["row"], "")))
                known[record["source_key"]] = record
                import_records.append(record)
                existing_count += not is_new
            new_mapped = [target for _source, target, _record, is_new in planned if is_new]
            summary = summarize(rows[0], new_mapped)
            source_headers = [" ".join(str(h).split()).casefold() for h in subset.headers]
            if (
                source_headers.count("box id") == 1
                and source_headers.count("location") == 1
                and "Location_id" in rows[0]
            ):
                box_index = source_headers.index("box id")
                for source_row, mapped_row, record, _is_new in planned:
                    if record.get("preserve_edits"):
                        continue
                    source_location = (
                        str(source_row[source_headers.index("location")] or "").strip().upper()
                    )
                    if source_location and not source_location.startswith(site + "-RS-"):
                        continue
                    putaway_rows.append(
                        {
                            "box": str(source_row[box_index]).strip().upper(),
                            "sku": str(mapped_row[rows[0].index("Sku")]).strip(),
                            "qty": mapped_row[rows[0].index("WMS Qty")],
                            "location": str(mapped_row[rows[0].index("Location_id")]).strip(),
                            **record,
                            "workbook_id": workbook_id,
                        }
                    )
            mapped = new_mapped
            if not mapped:
                continue
            appended_count += len(mapped)
            alignments = _template_alignments(session, base, title)
            # Insert new rows at the boundary; never overwrite an existing record.
            if last == props["gridProperties"]["rowCount"]:
                requests.append(
                    {
                        "appendDimension": {
                            "sheetId": sheet_id,
                            "dimension": "ROWS",
                            "length": len(mapped),
                        }
                    }
                )
            else:
                requests.append(
                    {
                        "insertDimension": {
                            "range": {
                                "sheetId": sheet_id,
                                "dimension": "ROWS",
                                "startIndex": last,
                                "endIndex": last + len(mapped),
                            },
                            "inheritFromBefore": True,
                        }
                    }
                )
            for c in range(len(rows[0])):
                if c in formula_cols or not any(row[c] != "" for row in mapped):
                    continue
                cells = []
                for row in mapped:
                    value = row[c]
                    cell = {}
                    if value != "":
                        if rows[0][c] in ("WMS Qty", "Actual Qty"):
                            try:
                                value = float(value)
                            except (ValueError, TypeError):
                                raise RiFilterError(
                                    "Received Qty không phải số; chưa ghi Sheet."
                                ) from None
                        cell["userEnteredValue"] = (
                            {"numberValue": value}
                            if isinstance(value, (int, float))
                            else {"stringValue": str(value)}
                        )
                    if rows[0][c] in ("Value left (%)", "Damage ratio"):
                        cell["userEnteredFormat"] = {
                            "numberFormat": {"type": "PERCENT", "pattern": "0%"}
                        }
                    elif str(rows[0][c]).strip().casefold() == "date":
                        cell["userEnteredFormat"] = {
                            "numberFormat": {"type": "DATE", "pattern": "mm/dd/yyyy"}
                        }
                    alignment = alignments[c] if c < len(alignments) else {}
                    if alignment:
                        cell.setdefault("userEnteredFormat", {}).update(alignment)
                    cells.append({"values": [cell]})
                fields = "userEnteredValue,userEnteredFormat.numberFormat"
                if c < len(alignments):
                    fields += "".join(",userEnteredFormat." + key for key in alignments[c])
                requests.append(
                    {
                        "updateCells": {
                            "start": {"sheetId": sheet_id, "rowIndex": last, "columnIndex": c},
                            "rows": cells,
                            "fields": fields,
                        }
                    }
                )
            total_qty += Decimal(summary["wms_qty"])
            all_skus.update(
                str(row[rows[0].index("Sku")]).strip()
                for row in mapped
                if str(row[rows[0].index("Sku")]).strip()
            )
            destinations.append(
                {
                    "kind": kind,
                    "count": len(mapped),
                    "start": last + 1,
                    "end": last + len(mapped),
                    "link": link,
                }
            )
        requests.extend(markers)
        result = {
            **(destinations[0] if destinations else {"link": link}),
            "count": appended_count,
            "existing_count": existing_count,
            "wms_qty": format(total_qty, "f"),
            "sku_count": len(all_skus),
            "destinations": destinations,
            "conflicts": conflicts,
            "preserved_count": sum(bool(r.get("preserve_edits")) for r in import_records),
            "restored_count": sum(bool(r.get("restored")) for r in import_records),
        }
        if preview:
            return {**result, "preview": True}
        receipt = {
            "workbook_id": workbook_id,
            # Keep earlier identities even if this pass defers an edited/deleted row.
            "records": list(known.values()),
            "written_at": time.time(),
            "putaway_rows": putaway_rows,
            "result": result,
        }
        if not requests:
            save_receipt(journal, {**receipt, "state": "done"})
            return result
        save_receipt(journal, {**receipt, "state": "pending"})
        try:
            response = session.post(base + ":batchUpdate", json={"requests": requests}, timeout=60)
        except Exception:
            raise RiFilterError(
                "Mất kết nối khi ghi Sheet; chưa xác nhận kết quả, không tự ghi lại."
            ) from None
        if response.status_code != 200:
            if 400 <= response.status_code < 500:
                journal.unlink(missing_ok=True)
            raise RiFilterError(
                "Google Sheets chưa xác nhận ghi thành công; kiểm tra quyền ghi và kết nối."
            )
        save_receipt(journal, {**receipt, "state": "done"})
        return result
