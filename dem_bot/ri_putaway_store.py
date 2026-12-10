"""Durable source-to-task claims for reused RI baskets.

Claims are committed with the first uncertain submit receipt. They are never
inferred from legacy SKU/quantity receipts and never released automatically:
an interrupted request can already have changed WMS stock.
"""


class SourceAssignmentError(ValueError):
    pass


def initialize(cx):
    cx.execute(
        "CREATE TABLE IF NOT EXISTS source_assignments "
        "(workbook TEXT NOT NULL, site TEXT NOT NULL, source_key TEXT NOT NULL, "
        "task TEXT NOT NULL, sku TEXT NOT NULL, fingerprint TEXT NOT NULL, "
        "PRIMARY KEY(workbook,site,source_key))"
    )
    cx.execute(
        "CREATE TABLE IF NOT EXISTS source_allocations "
        "(workbook TEXT NOT NULL, site TEXT NOT NULL, source_key TEXT NOT NULL, "
        "task TEXT NOT NULL, location TEXT NOT NULL, qty INTEGER NOT NULL, "
        "PRIMARY KEY(workbook,site,source_key))"
    )


def _identity(record, workbook):
    values = tuple(record.get(name) for name in ("source_key", "sku", "fingerprint"))
    if record.get("workbook_id") != workbook or not all(isinstance(v, str) and v for v in values):
        raise SourceAssignmentError(
            "Bản ghi RI thiếu định danh hoặc khác workbook; cập nhật Sheet lại trước khi rack."
        )
    return values


def available_records(cx, workbook, site, task, records):
    """Exclude only source identities proven assigned to a different task."""
    available, excluded, seen = [], 0, set()
    for record in records:
        key, sku, fingerprint = _identity(record, workbook)
        if key in seen:
            raise SourceAssignmentError("Lượt Sheet có định danh RI trùng; chưa rack.")
        seen.add(key)
        previous = cx.execute(
            "SELECT task,sku,fingerprint FROM source_assignments "
            "WHERE workbook=? AND site=? AND source_key=?",
            (workbook, site, key),
        ).fetchone()
        if previous is not None:
            if previous[1:] != (sku, fingerprint):
                raise SourceAssignmentError(
                    "Bản ghi RI đã được dùng cho rack nhưng nội dung đã đổi; cần đối chiếu trước khi tiếp tục."
                )
            if previous[0] != task:
                excluded += 1
                continue
        available.append(record)
    return available, excluded


def claim_records(cx, workbook, site, task, records, *, resolved=None):
    """Called inside the same transaction as the uncertain submit receipt."""
    available, excluded = available_records(cx, workbook, site, task, records)
    if excluded:
        raise SourceAssignmentError("Bản ghi RI đã thuộc task rack khác; chưa submit lại.")
    for record in available:
        key, sku, fingerprint = _identity(record, workbook)
        cx.execute(
            "INSERT OR IGNORE INTO source_assignments VALUES(?,?,?,?,?,?)",
            (workbook, site, key, task, sku, fingerprint),
        )
        assigned = cx.execute(
            "SELECT task,sku,fingerprint FROM source_assignments "
            "WHERE workbook=? AND site=? AND source_key=?",
            (workbook, site, key),
        ).fetchone()
        if assigned != (task, sku, fingerprint):
            raise SourceAssignmentError(
                "Bản ghi RI vừa được dùng cho task rack khác; chưa submit lại."
            )
        allocation = (resolved or {}).get(key)
        if allocation is not None:
            location, qty = allocation
            cx.execute(
                "INSERT OR IGNORE INTO source_allocations VALUES(?,?,?,?,?,?)",
                (workbook, site, key, task, location, qty),
            )
            previous = cx.execute(
                "SELECT task,location,qty FROM source_allocations "
                "WHERE workbook=? AND site=? AND source_key=?",
                (workbook, site, key),
            ).fetchone()
            if previous != (task, location, qty):
                raise SourceAssignmentError(
                    "Phân bổ bản ghi đã đổi sau khi bắt đầu rack; cần đối chiếu trước khi tiếp tục."
                )


def reconcile_allocations(cx, workbook, site, task, sku, records, allocations, resolved, prior):
    """Restore omitted completed sources only with task, source and receipt proof.

    A refreshed RI export excludes racked rows. Their original allocations stay
    in the ledger, so the remaining rows can resume without submitting them again.
    Older receipts with no source allocations retain the strict comparison rule.
    """
    saved = cx.execute(
        "SELECT a.source_key,a.location,a.qty FROM source_allocations a "
        "JOIN source_assignments s ON a.workbook=s.workbook AND a.site=s.site "
        "AND a.source_key=s.source_key AND a.task=s.task "
        "WHERE a.workbook=? AND a.site=? AND a.task=? AND s.sku=?",
        (workbook, site, task, sku),
    ).fetchall()
    saved_by_key = {key: (location, qty) for key, location, qty in saved}
    current_keys = {record["source_key"] for record in records}
    merged = dict(allocations)
    for key in current_keys & saved_by_key.keys():
        if resolved.get(key) != saved_by_key[key]:
            raise SourceAssignmentError(
                "Phân bổ bản ghi đã đổi sau khi bắt đầu rack; cần đối chiếu trước khi tiếp tục."
            )
    for location, qty, state in prior:
        if state != "accepted":
            raise SourceAssignmentError("Lượt trước chưa xác nhận; không submit lại.")
        at_location = {key: amount for key, loc, amount in saved if loc == location}
        if at_location:
            # A new source at an already completed location is not a receipt for
            # that source, even when its quantity happens to be identical.
            current_at_location = {key for key, (loc, _) in resolved.items() if loc == location}
            if sum(at_location.values()) != qty or current_at_location - at_location.keys():
                raise SourceAssignmentError("Phân bổ đã đổi tại location hoàn tất; chưa submit.")
            omitted = sum(amount for key, amount in at_location.items() if key not in current_keys)
            merged[location] = merged.get(location, 0) + omitted
        if merged.get(location) != qty:
            raise SourceAssignmentError(
                "Lượt trước chưa xác nhận hoặc phân bổ đã đổi; không submit lại."
            )
    return merged
