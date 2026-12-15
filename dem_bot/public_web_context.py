"""Bounded web context for explicitly selected public questions only."""

import json
import re
from datetime import datetime

from .commands import normalize_text
from .web_lookup import public_url, search_public


def prepare(text, *, force_search=False):
    plain = normalize_text(text)
    weather = bool(re.search(r'\b(thoi tiet|du bao mua|nhiet do)\b', plain))
    if not force_search and weather and not re.search(r'\b(o|tai|cho)\s+\S+', plain):
        return {'code': 'web_location_needed', 'question': 'Bạn muốn xem thời tiết ở tỉnh/thành nào? Ví dụ: “Thời tiết hôm nay tại Đà Nẵng”.'}
    if not force_search and not weather and not re.search(
        r'\b(hom nay|hien tai|moi nhat|tin tuc|ty gia|gia vang|tra cuu|tim kiem|tren mang|internet|tren web)\b', plain
    ):
        return None
    sources = []
    for row in search_public(text)[:4]:
        url = str(row.get('href', ''))
        if public_url(url):
            sources.append({'title': str(row.get('title', 'Nguồn'))[:180],
                            'url': url, 'snippet': str(row.get('body', ''))[:800]})
    if not sources:
        return {'question': 'Chưa tìm được nguồn Internet để xác minh thông tin mới. Bạn thử lại sau hoặc ghi rõ chủ đề và địa điểm nhé.'}
    return {'sources': sources, 'context': json.dumps({
        'checked_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'search_snippets': sources,
    }, ensure_ascii=False)}
