"""Committed RI identities, scoped to warehouse and destination workbook.

Each import receipt is a single atomic document. A pending receipt blocks further
writes because a lost Sheets response must never cause an automatic append.
"""

import json
from pathlib import Path
import uuid

from .ri_filter import RiFilterError


def save_receipt(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def committed_records(directory, site, workbook_id):
    records: dict[str, dict] = {}
    for path in Path(directory).glob(f"written-{site}-*.json"):
        try:
            receipt = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(receipt, dict):
                raise ValueError()
            # Legacy receipts have no workbook namespace. An uncertain legacy
            # write must still block until a human establishes its outcome.
            if receipt.get("workbook_id", workbook_id) != workbook_id:
                continue
            if receipt.get("state") != "done":
                raise RiFilterError(
                    "Kho này có lượt ghi Sheet chưa xác nhận; kiểm tra trước khi ghi thêm để tránh trùng."
                )
            for record in receipt.get("records", []):
                key = record["source_key"]
                previous = records.get(key)
                if previous and (previous["fingerprint"], previous["title"]) != (
                    record["fingerprint"],
                    record["title"],
                ):
                    raise RiFilterError("Nhật ký RI có bản ghi mâu thuẫn; chưa ghi thêm vào Sheet.")
                records[key] = record
        except (ValueError, TypeError, KeyError):
            raise RiFilterError(
                "Nhật ký cập nhật RI không hợp lệ; cần kiểm tra trước khi ghi thêm."
            ) from None
    return records
