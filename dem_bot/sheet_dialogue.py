"""Deterministic completion of simple Sheet requests with a missing warehouse."""

import re
from datetime import datetime

from .natural_commands import natural_text


def advance(text, waiting):
    value = natural_text(text)
    match = re.fullmatch(
        r'(?:dan sheet|sheet|cap nhat sheet)(?: (vndl|vndb))? (?:ngay )?(\d{1,2}/\d{1,2}/\d{4})', value)
    if match:
        try:
            day = datetime.strptime(match[2], '%d/%m/%Y').strftime('%d/%m/%Y')
        except ValueError:
            return None, None, 'Ngày này không hợp lệ. Bạn muốn cập nhật ngày nào?'
        if match[1]:
            return None, f'sheet {match[1].upper()} {day}', None
        return day, None, f'Bạn muốn cập nhật Sheet ngày {day} cho kho VNDL hay VNDB?'
    if waiting:
        site = re.fullmatch(r'(?:kho )?(l|b|vndl|vndb)', value)
        if site:
            name = {'l': 'VNDL', 'b': 'VNDB'}.get(site[1], site[1].upper())
            return None, f'sheet {name} {waiting}', None
    return None, None, None
