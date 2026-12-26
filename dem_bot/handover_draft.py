"""Versioned SPX extra-order edits; source evidence stays immutable."""

from datetime import date
from functools import wraps
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import uuid

from .mail_report import MailReportError
from .handover_spx import _state

_LOCK = threading.RLock()


def serialized(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with _LOCK:
            return function(*args, **kwargs)
    return wrapped


def normalize(codes):
    if not isinstance(codes, list) or len(codes) > 1500:
        raise MailReportError('Danh sách đơn dư không hợp lệ (tối đa 1500 mã).')
    result = set()
    for code in codes:
        if not isinstance(code, str) or not re.fullmatch(r'SPXVN[A-Z0-9]{1,40}', code.strip().upper()):
            raise MailReportError('Mã đơn phải bắt đầu SPXVN và chỉ chứa chữ, số.')
        result.add(code.strip().upper())
    return sorted(result)


def project(base, codes, missing_codes=None):
    codes = normalize(codes)
    sent = set(base['sent_codes'])
    received = set(base['received_codes'])
    statuses = base['spx_statuses']
    if sent.intersection(codes):
        raise MailReportError('Mã có trong danh sách SPX bàn giao không thể thêm làm đơn dư.')
    missing = set(normalize(missing_codes)) if missing_codes is not None else sent - received
    if not missing <= sent:
        raise MailReportError('Đơn thiếu phải có trong danh sách SPX bàn giao.')
    # Unknown extras remain in the attachment until evidence identifies them.
    protected = {c for c in received - sent if _state(statuses.get(c)) != 'other'}
    received = sorted((sent - missing) | protected | set(codes))
    extra = [c for c in codes if _state(statuses.get(c)) != 'returned']
    return dict(received_codes=received, extra=extra,
                missing=sorted(sent - set(received)),
                excluded_returned_extra=sorted(c for c in set(received) - sent - set(extra)
                                               if _state(statuses.get(c)) == 'returned'))


def _load(data_dir, owner):
    from .handover_mail import pending_path
    try:
        report = json.loads(pending_path(data_dir, owner).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise MailReportError('Chưa có bản đối soát chờ chỉnh sửa.') from None
    if not report.get('draft_source') or not report.get('revision'):
        raise MailReportError('Bản cũ chưa hỗ trợ chỉnh sửa. Chạy đối soát một lần để tạo bản mới.')
    return report


def view(report):
    base = report['draft_source']
    codes = report.get('draft_codes', sorted(set(base['received_codes']) - set(base['sent_codes'])))
    return dict(revision=report['revision'], codes=codes,
                missing_codes=report.get('missing', sorted(set(base['sent_codes']) - set(base['received_codes']))),
                sent_codes=base['sent_codes'],
                statuses=base['spx_statuses'], email_body=report['email_body'],
                unresolved_codes=sorted(c for c in (set(base['sent_codes']) ^ set(base['received_codes'])) | set(codes)
                                        if _state(base['spx_statuses'].get(c)) not in ('returned', 'other')),
                requires_update=bool(report.get('refresh_requires_update')),
                email_ready=not report.get('refresh_requires_update'),
                received_count=report['received_count'], extra_count=len(report['extra']))


@serialized
def request(data_dir, owner, action, payload=None):
    from . import handover, handover_mail, handover_spx, handover_wms
    payload = {} if payload is None else payload
    if not isinstance(payload, dict) or action not in ('load', 'update', 'confirm', 'refresh'):
        raise MailReportError('Thao tác bản nháp không hợp lệ.')
    report = _load(data_dir, owner)
    if action == 'load':
        return dict(ok=True, data=view(report))
    if payload.get('revision') != report['revision']:
        raise MailReportError('Bảng đã cũ. Mở lại bản nháp mới nhất trước khi chỉnh hoặc gửi.')
    if action == 'confirm':
        return handover_mail.confirm(data_dir, owner)
    if handover_mail.mail._configuration(data_dir)['sender'] != report.get('sender'):
        raise MailReportError('Tài khoản Gmail đã đổi; chưa cập nhật bản nháp cũ.')
    delivery = Path(data_dir) / 'handover' / 'delivery.sqlite3'
    if delivery.exists():
        from contextlib import closing
        with closing(sqlite3.connect(delivery)) as cx:
            if cx.execute('SELECT 1 FROM delivery WHERE sender=? AND day=? LIMIT 1',
                          (report['sender'].casefold(), report['date'])).fetchone():
                raise MailReportError('Báo cáo đã gửi hoặc đang chờ xác minh gửi; không sửa bản này.')
    codes = normalize(payload.get('codes'))
    base = dict(report['draft_source'])
    statuses = dict(base['spx_statuses'])
    if action == 'refresh':
        candidates = (set(base['received_codes']) ^ set(base['sent_codes'])) | set(codes)
        unresolved = sorted(c for c in candidates if _state(statuses.get(c)) not in ('returned', 'other'))
        if not unresolved:
            return dict(ok=True, message='Các mã đã có trạng thái.', data=view(report))
        statuses.update(handover_spx.query(Path(data_dir).parent, unresolved))
        base['spx_statuses'] = statuses
        refreshed = dict(report, draft_source=base, revision=uuid.uuid4().hex,
                         refresh_requires_update=True, email_ready=False)
        # Refresh evidence only; never apply unsaved edits or regenerate attachments.
        pending = handover_mail.pending_path(data_dir, owner)
        temporary = pending.with_suffix('.tmp')
        temporary.write_text(json.dumps(refreshed, ensure_ascii=False), encoding='utf-8')
        temporary.replace(pending)
        remaining = sum(_state(statuses.get(c)) not in ('returned', 'other') for c in unresolved)
        return dict(ok=True, message=f'Đã tra lại {len(unresolved)} mã; còn {remaining} mã chưa xác minh. Bấm Cập nhật để tạo lại bản mail.',
                    data=view(refreshed))
    candidates = (set(base['received_codes']) - set(base['sent_codes'])) | set(codes)
    new = sorted(c for c in candidates if _state(statuses.get(c)) not in ('returned', 'other'))
    if new:
        statuses.update(handover_spx.query(Path(data_dir).parent, new))
    base['spx_statuses'] = statuses
    base['received_codes'] = sorted(set(base['received_codes']) |
                                    {c for c in codes if _state(statuses.get(c)) == 'returned'})
    changes = project(base, codes, payload.get('missing_codes', report.get('missing')))
    original_path = Path(report['report_path']).resolve()
    root = (Path(data_dir) / 'handover').resolve()
    if not original_path.is_relative_to(root):
        raise MailReportError('Đường dẫn bản nháp không hợp lệ.')
    if hashlib.sha256(original_path.read_bytes()).hexdigest() != report['report_sha256']:
        raise MailReportError('File đã bị sửa bên ngoài. Chưa ghi đè; hãy đối soát lại.')
    revision = uuid.uuid4().hex
    updated = dict(report, **changes)
    updated.update(draft_source=base, draft_codes=codes, revision=revision, refresh_requires_update=False,
                   received_count=len(changes['received_codes']),
                   spx_unknown_extra=sorted(c for c in changes['extra'] if _state(statuses.get(c)) not in ('returned', 'other')),
                   email_ready=True)
    day = date.fromisoformat(report['date'])
    updated['email_body'] = handover_wms.email_body(
        day, report['sent_count'], updated['received_count'], updated['missing'], updated['extra'],
        unknown=sorted(set(report.get('unknown', [])) | set(updated['spx_unknown_extra'])))
    content = handover.fill_template(handover.TEMPLATE.read_bytes(), base['sent_codes'],
                                    changes['received_codes'], day,
                                    excluded_extra=changes['excluded_returned_extra'])
    path = original_path.with_name('DOI-SOAT-SPX-' + report['date'] + '-' + revision + '.xlsx')
    path.write_bytes(content)
    updated['report_path'] = str(path)
    handover_mail.prepare(data_dir, owner, updated)
    return dict(ok=True, message='Đã cập nhật nội dung mail và file theo chỉnh sửa. Chưa gửi mail.',
                data=view(updated))
