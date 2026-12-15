"""Day-level aggregation of handover evidence; never selects mail recipients."""

import base64
import re
from collections import defaultdict
from html.parser import HTMLParser

from .mail_report import MailReportError


class _CurrentHtml(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text = []
        self.quoted = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'blockquote' or 'gmail_quote' in attributes.get('class', '').split():
            self.quoted = True
        if tag in ('div', 'br', 'p') and not self.quoted:
            self.text.append('\n')

    def handle_data(self, data):
        if not self.quoted:
            self.text.append(data)


def trip_id(payload):
    """Extract an explicit LH from current plain-text content, excluding quotes."""
    texts = []
    def visit(part, depth=0):
        if depth > 30:
            raise MailReportError("Cấu trúc nội dung thư SPX quá sâu.")
        if part.get('mimeType') in ('text/plain', 'text/html') and not part.get('filename'):
            data = part.get('body', {}).get('data', '')
            if isinstance(data, str) and len(data) <= 200000:
                try:
                    text = base64.urlsafe_b64decode(data + '=' * (-len(data) % 4)).decode('utf-8')
                    if part.get('mimeType') == 'text/html':
                        parser = _CurrentHtml()
                        parser.feed(text)
                        text = ''.join(parser.text)
                    text = re.split(r'(?m)^(?:On .*wrote:|Vào .*viết:|>)', text)[0]
                    texts.append(text)
                except (ValueError, UnicodeError):
                    pass
        for child in part.get('parts', []):
            visit(child, depth+1)
    visit(payload)
    identifiers = set(re.findall(r'(?i)\b(?:Mã\s*)?LH\s*[:：]\s*([A-Z0-9_-]+)', '\n'.join(texts)))
    if len(identifiers) > 1:
        raise MailReportError("Mail chứa nhiều mã LH; chưa xác định chuyến cho file đính kèm.")
    return next(iter(identifiers), '').upper()


def aggregate(sources):
    """Union distinct trips, deduplicate resends, reject unclear revisions."""
    by_trip = defaultdict(list)
    for source in sources:
        if not source.get('thread_id'):
            raise MailReportError("Thư SPX thiếu luồng mail; chưa xác định nguồn.")
        by_trip[source.get('trip_id') or 'unassigned'].append(source)
    for trip, entries in by_trip.items():
        versions = {tuple(sorted(s['codes'])) for s in entries}
        if len(versions) > 1:
            raise MailReportError(
                f"Có nhiều file bàn giao khác nội dung cho LH {trip}; "
                "chưa rõ bản sửa hay bổ sung, chưa gộp."
            )
    if 'unassigned' in by_trip and len(by_trip) > 1:
        raise MailReportError("Có file SPX thiếu mã LH trong ngày nhiều chuyến; chưa tự gộp.")
    owners = defaultdict(set)
    for trip, entries in by_trip.items():
        for code in entries[0]['codes']:
            owners[code].add(trip)
    duplicates = sorted(code for code, trips in owners.items() if len(trips) > 1)
    for source in sources:
        source['code_count'] = len(source['codes'])
        source['duplicate_trip_codes'] = duplicates
    return sorted(owners)
