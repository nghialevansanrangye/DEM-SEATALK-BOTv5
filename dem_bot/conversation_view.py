"""Deterministic conversation wording; never let a model authorize a send."""

import hashlib
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .commands import normalize_text


def approval(text):
    # Bare 'dung' can mean stop. Negations/extra clauses never count as approval.
    value = text.strip().casefold().rstrip(".! ")
    if not value:
        return False
    return value == "đúng" or normalize_text(value) in {
        "ok", "okay", "oke", "ok lam di", "dong y", "lam di", "gui di", "xac nhan",
    }


def preview(command, registry):
    request = registry.parse(command)
    description = next(c["description"] for c in registry.describe() if c["id"] == request.command_id)
    if request.command_id == "report.export":
        period = request.done_date or f"{request.export_days} ngày gần nhất"
        description = f"Cập nhật Sheet {request.site or 'VNDL và VNDB'}, lấy RI trong {period}."
        if request.filters:
            description += " Điều kiện: " + json.dumps(request.filters, ensure_ascii=False) + ". Không dùng bộ lọc mặc định; vẫn giữ điều kiện Damage."
        else:
            description += " Lọc mặc định: Damage, có Box, Location RS hoặc trống."
        if request.args:
            description += " " + json.dumps(request.args, ensure_ascii=False)
    else:
        details = [request.site, request.done_date, request.location, request.return_3pl]
        details.append(request.device_id)
        description += " " + ", ".join(str(v) for v in details if v)
        labels = {'awb': 'Vận đơn', 'awbs': 'Vận đơn', 'sku': 'SKU', 'code': 'Mã quét',
                  'qty': 'Số lượng', 'good': 'Good', 'damage': 'Dame', 'cause': 'Nguồn lỗi',
                  'degree': 'Mức độ', 'qc_note': 'Ghi chú QC', 'judge_note': 'Ghi chú Judging',
                  'good_basket': 'Rổ Good', 'dame_basket': 'Rổ Dame', 'kind': 'Loại', 'choice': 'Luồng mail'}
        for field, value in (request.args or {}).items():
            if field in labels and value is not None:
                description += f"\n{labels[field]}: {value}"
    return description.strip() + "\nBạn muốn tôi thực hiện nhé? Trả lời ‘ok’ hoặc ‘làm đi’; có thể sửa yêu cầu hoặc hủy."


def mail_stamp(data_dir, kind='wh'):
    """Bind approval to the prepared draft; replacing any draft invalidates it."""
    if kind == 'spx':
        try:
            reports = []
            for path in sorted((Path(data_dir) / 'handover').glob('pending-*.json')):
                report = json.loads(path.read_text(encoding='utf-8'))
                report.pop('authorized_actor', None)
                reports.append((path.name, report))
            return hashlib.sha256(json.dumps(reports, sort_keys=True).encode()).hexdigest() if reports else None
        except (OSError, ValueError, TypeError):
            return None
    path = Path(data_dir) / "bot.sqlite3"
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            rows = connection.execute(
                "SELECT owner,report_path,created_at,sender,recipients,subject,mail_preview "
                "FROM pending_email_reports WHERE state='pending' ORDER BY owner"
            ).fetchall()
        return hashlib.sha256(repr(rows).encode()).hexdigest() if rows else None
    except sqlite3.Error:
        return None
