"""Monthly view over saved sessions: one authoritative source for export and statistics."""

from .config import SITES

import hashlib
import json
import re
from .ledger_dates import date

NOTE_COLUMNS = {"Reasons", "Detail reasons", "Issue", "Remark"}
COMMON_INDICES = [i for i in range(31) if i not in {11, 12, 13, 18, 19, 20, 25, 26}]


def period(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}", value):
        raise ValueError("Chọn tháng/năm hợp lệ.")
    year, month = map(int, value.split("-"))
    if not 2000 <= year <= 2100 or not 1 <= month <= 12:
        raise ValueError("Tháng/năm không hợp lệ.")
    return value


def revision(row):
    return hashlib.sha256(
        json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def validate_rows(headers, rows):
    indices = {h: i for i, h in enumerate(headers)}
    if "Day" not in indices or "Sku" not in indices:
        raise ValueError("Thiếu cột Day hoặc Sku.")
    for n, row in enumerate(rows, 1):
        if not str(row[indices["Sku"]]).strip():
            raise ValueError("Dòng " + str(n) + " thiếu SKU.")
        if not date(row[indices["Day"]]):
            raise ValueError(
                "Dòng " + str(n) + " cần ngày Day dạng dd/mm/yyyy để xếp vào sổ tháng."
            )


def collect(cx, site, selected, canonical, term=""):
    period(selected)
    items = []
    periods = set()
    invalid = 0
    for sid, title, created, raw in cx.execute(
        "SELECT id,title,created,rows_json FROM sessions WHERE site=? ORDER BY created,id", (site,)
    ):
        payload = json.loads(raw)
        headers = payload["headers"]
        indices = {h: i for i, h in enumerate(headers)}
        for index, row in enumerate(payload["rows"]):
            values = [
                row[indices[h]] if h in indices and indices[h] < len(row) else "" for h in canonical
            ]
            if not str(values[7]).strip():
                continue
            day = date(values[0])
            if not day:
                invalid += 1
                continue
            p = day.strftime("%Y-%m")
            periods.add(p)
            if p != selected:
                continue
            if term and term.casefold() not in " ".join(str(v) for v in values).casefold():
                continue
            items.append(
                dict(
                    session_id=sid,
                    row_index=index,
                    revision=revision([raw, index]),
                    values=values,
                    title=title,
                    created=created,
                )
            )
    items.sort(key=lambda r: (date(r["values"][0]), r["created"], r["session_id"], r["row_index"]))
    return dict(items=items, periods=sorted(periods, reverse=True), invalid_date=invalid)


def mutate_row(cx, site, payload, canonical=None, delete=False):
    sid = payload.get("session_id")
    index = payload.get("row_index")
    if type(index) is not int or index < 0:
        raise ValueError("Dòng không hợp lệ.")
    found = cx.execute(
        "SELECT rows_json FROM sessions WHERE id=? AND site=?", (sid, site)
    ).fetchone()
    if not found:
        raise ValueError("Không tìm thấy dòng thuộc kho đã chọn.")
    contents = json.loads(found[0])
    rows = contents["rows"]
    headers = contents["headers"]
    if index >= len(rows):
        raise ValueError("Không tìm thấy dòng.")
    if revision([found[0], index]) != payload.get("revision"):
        raise ValueError("Phiên đã thay đổi ở nơi khác. Làm mới sổ rồi thao tác lại.")
    row = rows[index]
    if delete:
        rows.pop(index)
    else:
        changes = payload.get("changes", payload.get("notes"))
        allowed = NOTE_COLUMNS | ({canonical[i] for i in COMMON_INDICES} if canonical else set())
        if not isinstance(changes, dict) or not changes or not set(changes) <= allowed:
            raise ValueError("Chỉ sửa cột kiểm kê thường dùng hoặc ghi chú.")
        if any(not isinstance(v, str) or len(v) > 4000 for v in changes.values()):
            raise ValueError("Mỗi ô tối đa 4.000 ký tự.")
        for name, value in changes.items():
            if name not in headers:
                raise ValueError("Phiên cũ thiếu cột " + name + ".")
            col = headers.index(name)
            while len(row) <= col:
                row.append("")
            row[col] = value
        if canonical:
            validate_rows(headers, [row])
            if "WH" in headers:
                wh = str(row[headers.index("WH")]).strip().upper()
                if wh in SITES and wh != site:
                    raise ValueError("Không chuyển dữ liệu sang kho khác bằng cột WH.")
            for name in ("WMS Qty", "Actual Qty"):
                if name in changes and name in headers:
                    value = str(row[headers.index(name)]).strip()
                    if value and not re.fullmatch(r"\d+(?:\.\d+)?", value):
                        raise ValueError(name + " phải là số không âm.")
    updated = json.dumps(contents, ensure_ascii=False)
    if rows:
        cx.execute(
            "UPDATE sessions SET rows_json=?,row_count=? WHERE id=? AND site=?",
            (updated, len(rows), sid, site),
        )
    else:
        cx.execute("DELETE FROM sessions WHERE id=? AND site=?", (sid, site))
    return dict(
        revision=None if delete else revision([updated, index]),
        deleted=delete,
        saved=not delete,
        values=(
            None
            if delete or not canonical
            else [
                row[headers.index(h)] if h in headers and headers.index(h) < len(row) else ""
                for h in canonical
            ]
        ),
    )


def edit_notes(cx, site, payload):
    return mutate_row(cx, site, payload)
