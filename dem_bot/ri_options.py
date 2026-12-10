"""Explicit optional RI filters, shared by commands and the spreadsheet reader."""

from datetime import datetime
import re
import unicodedata

FILTER_COLUMNS = {
    "quality": "sku quality",
    "box": "box id",
    "loc": "location",
    "done": "done time",
    "3pl": "return 3pl",
    "received": "received time",
    "qty": "received qty",
}


def normalize_filter_text(value):
    plain = unicodedata.normalize("NFD", str(value).casefold()).replace("đ", "d")
    return " ".join("".join(c for c in plain if not unicodedata.combining(c)).split())


def column_name(key):
    return FILTER_COLUMNS.get(key, key).replace("_", " ")


def is_date_filter(key):
    return column_name(key).split()[-1] in ("time", "date")


def validate_filters(filters):
    if not isinstance(filters, dict) or not filters:
        raise ValueError("Cần ít nhất một điều kiện lọc.")
    for key, value in filters.items():
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9_ ./()%+\-]{0,99}", key)
            or not isinstance(value, str)
            or not value.strip()
            or len(value) > 400
        ):
            raise ValueError("Dùng tên cột=giá trị; tên cột phải khớp file RI.")
        if key == "done":
            if not re.fullmatch(r"[0-9]{2}/[0-9]{2}/[0-9]{4}", value):
                raise ValueError("Done Time trong lệnh phải dùng dd/mm/yyyy.")
            try:
                datetime.strptime(value, "%d/%m/%Y")
            except ValueError:
                raise ValueError("Ngày Done Time không hợp lệ.") from None
        elif key == "3pl":
            if value not in ("SPX", "GHN", "GHN,SPX"):
                raise ValueError("3pl phải là SPX, GHN hoặc SPX,GHN.")
        elif key == "box":
            if value not in ("co", "trong") and not re.fullmatch(
                r"RIB[0-9]+(?:,RIB[0-9]+)*", value
            ):
                raise ValueError("Dùng box=có, box=trống hoặc box=RIB00122,RIB00124.")
        elif key == "quality":
            if value != "damage":
                raise ValueError("Sku Quality cố định là Damage; không chọn quality khác.")
        elif key == "loc":
            for loc in value.split(","):
                if loc not in ("RS", "TRONG") and not re.fullmatch(
                    r"(?:VNDB|VNDL)(?:-[A-Z0-9_]+){5,}", loc
                ):
                    raise ValueError("loc=RS, loc=trống, loc=RS,trống hoặc mã location đầy đủ.")
        elif is_date_filter(key) and re.fullmatch(r"\d{1,2}/\d{1,2}/\d{2,4}", value):
            try:
                if not re.fullmatch(r"[0-9]{2}/[0-9]{2}/[0-9]{4}", value):
                    raise ValueError()
                datetime.strptime(value, "%d/%m/%Y")
            except ValueError:
                raise ValueError(
                    f"Ngày của {column_name(key)} không hợp lệ; dùng dd/mm/yyyy."
                ) from None
    return filters


def parse_filters(text):
    """Input is command-normalized (lowercase, unaccented). Order is irrelevant."""
    filters = {}
    aliases = {column: key for key, column in FILTER_COLUMNS.items()}
    aliases["return"] = "3pl"
    token_pattern = re.compile(
        r"""\s*(?P<key>"[^"]+"|'[^']+'|[a-z0-9_][a-z0-9_ ./()%+\-]*?)\s*=\s*"""
        r"""(?P<value>"[^"]*"|'[^']*'|[^\s="']+)(?=\s|$)"""
    )
    position = 0
    while position < len(text):
        match = token_pattern.match(text, position)
        if match is None:
            raise ValueError("Dùng tên cột=giá trị; giá trị có dấu cách đặt trong dấu nháy kép.")
        position = match.end()
        key = normalize_filter_text(match["key"].strip("\"'").replace("_", " "))
        value = match["value"].strip("\"'")
        key = aliases.get(key, key)
        if key in filters:
            raise ValueError("Không lặp điều kiện " + key + ".")
        if key in ("loc", "3pl"):
            parts = [part.strip().upper() for part in value.split(",")]
            parts = ["TRONG" if p in ("BLANK", "BLANKS") else p for p in parts]
            if key == "3pl":
                carrier_aliases = {
                    "SPX EXPRESS": "SPX",
                    "GIAO HANG NHANH": "GHN",
                    "GHN - HANG CONG KENH": "GHN",
                }
                parts = [carrier_aliases.get(part, part) for part in parts]
            value = ",".join(sorted(set(parts)))
        elif key == "box":
            value = {"filled": "co", "blank": "trong", "blanks": "trong"}.get(value, value)
            if value not in ("co", "trong"):
                value = ",".join(sorted(set(value.upper().split(","))))
        filters[key] = value
    return validate_filters(filters)
