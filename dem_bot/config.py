"""Configuration parsing. Environment values override the project's .env file."""

import os
import re
from pathlib import Path

SITES = ("VNDL", "VNDB")


def load_env(path, environ=None):
    """Load simple KEY=value entries without shell expansion or secret logging."""
    target = os.environ if environ is None else environ
    path = Path(path)
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            target.setdefault(key, value)


def positive_int(name, default, environ=None):
    target = os.environ if environ is None else environ
    try:
        value = int(target.get(name, str(default)))
    except (ValueError, TypeError):
        raise ValueError(f"{name} phải là số nguyên dương.") from None
    if value <= 0:
        raise ValueError(f"{name} phải là số nguyên dương.")
    return value
