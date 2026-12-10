"""Bounded Chrome operations for the supplied RI export API contract."""

import re
from urllib.parse import urlsplit

MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024
DAYS_30 = 30 * 86400
EXPORT_RANGES = {7 * 86400: 2, DAYS_30: 3, 90 * 86400: 4}


def validate_request(args):
    if not isinstance(args, dict):
        raise ValueError("Lệnh xuất báo cáo không hợp lệ.")
    operation = args.get("operation")
    common = {"operation", "site", "identity"}
    fields = {
        "list": {"start", "end", "page"},
        "create": {"start", "end"},
        "download": {"url"},
        "search_asn": {"tracking", "page"},
    }
    if operation == "create" and "date_reference" in args:
        fields["create"] = fields["create"] | {"date_reference"}
    if (
        operation not in fields
        or set(args) != common | fields[operation]
        or args["site"] not in ("VNDL", "VNDB")
        or not isinstance(args["identity"], str)
        or not re.fullmatch(r"[a-f0-9]{64}", args["identity"])
    ):
        raise ValueError("Lệnh xuất báo cáo không hợp lệ.")
    if operation == "search_asn":
        if (
            not isinstance(args["tracking"], str)
            or not re.fullmatch(r"SPXVN[0-9]+[A-Z]*", args["tracking"])
            or len(args["tracking"]) > 100
            or type(args["page"]) is not int
            or not 1 <= args["page"] <= 100
        ):
            raise ValueError("Mã vận đơn hoặc trang Order Return không hợp lệ.")
    elif operation in ("list", "create"):
        if (
            type(args["start"]) is not int
            or type(args["end"]) is not int
            or not 0 < args["start"] < args["end"] < 4102444800
            or (operation == "list" and args["end"] - args["start"] > DAYS_30)
        ):
            raise ValueError("Khoảng thời gian xuất không hợp lệ.")
        if operation == "create":
            if "date_reference" in args:
                if (
                    type(args["date_reference"]) is not int
                    or args["date_reference"] != 2
                    or args["end"] - args["start"] != 86399
                    or (args["start"] + 7 * 3600) % 86400 != 0
                ):
                    raise ValueError(
                        "Xuất theo ngày cần đủ ngày theo giờ Việt Nam, date_reference=2."
                    )
            elif args["end"] - args["start"] not in EXPORT_RANGES:
                raise ValueError("Báo cáo chỉ hỗ trợ 7, 30 hoặc 90 ngày gần nhất.")
        if operation == "list" and (type(args["page"]) is not int or not 1 <= args["page"] <= 100):
            raise ValueError("Trang báo cáo không hợp lệ.")
    else:
        validate_download_url(args["url"])
    return dict(args)


def validate_download_url(value):
    try:
        if not isinstance(value, str) or not 1 <= len(value) <= 8192:
            raise ValueError()
        url = urlsplit(value)
        if (
            url.scheme != "https"
            or url.hostname != "wms.ssc.shopee.vn"
            or url.port not in (None, 443)
            or url.username
            or url.password
            or url.fragment
            or not url.path.startswith("/rms_uss_downloads/api/")
            or any(ord(c) <= 32 or ord(c) == 127 for c in value)
            or "\\" in value
            or "%" in url.path
            or any(part in (".", "..") for part in url.path.split("/"))
        ):
            raise ValueError()
    except ValueError:
        raise ValueError("Đường dẫn tải báo cáo WMS không hợp lệ.") from None
    return value
