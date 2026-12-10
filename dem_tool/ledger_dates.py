"""Date parsing shared by the monthly inspection ledger."""

import datetime as dt

import re


def text(v):
    return str(v if v is not None else "").strip()


def date(value):
    value = text(value)
    match = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", value)
    try:
        if match:
            return dt.date(int(match[3]), int(match[2]), int(match[1]))
        return dt.date.fromisoformat(value[:10])
    except (ValueError, TypeError):
        return None
