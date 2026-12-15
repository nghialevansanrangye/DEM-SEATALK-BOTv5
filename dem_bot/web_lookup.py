"""Explicit public web lookup, isolated from credentials and command execution."""

import re
from urllib.parse import urlsplit

from .commands import normalize_text


def public_url(url):
    parsed = urlsplit(url)
    return (parsed.scheme in {'https', 'http'} and bool(parsed.hostname)
            and not parsed.username and len(url) <= 1500)


def search_public(text, client=None):
    if client is None:
        from ddgs import DDGS
        client = DDGS(timeout=8)
    for backend in ('duckduckgo', 'google'):
        try:
            rows = client.text(text, max_results=4, backend=backend, safesearch='moderate')
            rows = [r for r in rows[:4] if public_url(str(r.get('href', '')))]
            if rows:
                return rows
        except Exception:
            continue
    return []


def requested(text):
    value = normalize_text(text)
    return bool(re.search(r'\b(tra cuu|tim|tim kiem|tra|xem)\b.*\b(internet|tren mang|tren web|google)\b', value))


def public_topic(text):
    """Only prewritten public queries may leave DEM; never interpolate user text."""
    value = normalize_text(text)
    topics = {
        'sum': 'site:support.microsoft.com Excel SUM function',
        'sumif': 'site:support.microsoft.com Excel SUMIF function',
        'sumifs': 'site:support.microsoft.com Excel SUMIFS function',
        'vlookup': 'site:support.microsoft.com Excel VLOOKUP function',
        'xlookup': 'site:support.microsoft.com Excel XLOOKUP function',
        'countif': 'site:support.microsoft.com Excel COUNTIF function',
        'pivot': 'site:support.microsoft.com Excel PivotTable',
    }
    for topic, query in topics.items():
        if re.search(r'\b' + topic + r'\b', value):
            return query
    return None


def lookup(text, search=None):
    # Never attach conversation history, files, session cookies or account details.
    if re.search(r'(?i)(@|SPXVN\w+|RIB\w+|cookie|token|password|mat khau|api.?key|skey)', normalize_text(text)):
        return {'ok': False, 'code': 'web_private', 'message': 'Hãy nhập chủ đề công khai để tra cứu, không kèm mã đơn, tài khoản hoặc thông tin đăng nhập.'}
    query = public_topic(text)
    if query is None:
        return {'ok': False, 'code': 'web_private', 'message': 'Chế độ riêng tư không gửi câu chat ra Internet. Hiện hỗ trợ tra cứu chủ đề Excel SUM, SUMIF, SUMIFS, VLOOKUP, XLOOKUP, COUNTIF và Pivot bằng truy vấn công khai dựng sẵn; câu hỏi khác vẫn được AI local trả lời.'}
    try:
        if search is None:
            rows = search_public(query)
        else:
            rows = search(query, max_results=4, backend='duckduckgo', safesearch='moderate')
        sources = []
        for row in rows[:4]:
            url = str(row.get('href', ''))
            if not public_url(url):
                continue
            sources.append({'title': str(row.get('title', 'Nguồn'))[:180],
                            'url': url[:1500], 'snippet': str(row.get('body', ''))[:400]})
        if not sources:
            raise ValueError('No sources')
        message = 'Kết quả tìm trên Internet (trích đoạn tìm kiếm, chưa đọc toàn bộ trang):\n\n'
        message += '\n\n'.join(f"{i}. {s['title']}\n{s['snippet']}\n{s['url']}" for i, s in enumerate(sources, 1))
        return {'ok': True, 'code': 'web_results', 'message': message, 'sources': sources}
    except Exception:
        return {'ok': False, 'code': 'web_unavailable',
                'message': 'Chưa tra cứu Internet được lúc này. Có thể mất mạng hoặc dịch vụ tìm kiếm giới hạn lượt; tôi chưa có nguồn để xác minh.'}
