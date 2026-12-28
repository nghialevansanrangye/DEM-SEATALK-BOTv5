"""Bounded text commands shared by the desktop and future chat adapters.

This is an explicit rule parser, not a language model. A new capability adds a
CommandSpec and a service handler; channel adapters never execute user text.
"""

from dataclasses import dataclass, replace
from datetime import datetime
import re
import unicodedata
from .ri_options import parse_filters

MAX_COMMAND_LENGTH = 512


class CommandError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class CommandRequest:
    command_id: str
    site: str | None = None
    location: str | None = None
    done_date: str | None = None
    return_3pl: str | None = None
    filters: dict | None = None
    device_id: str | None = None
    export_days: int = 30
    args: dict | None = None


@dataclass(frozen=True)
class CommandSpec:
    command_id: str
    description: str
    examples: tuple[str, ...]
    patterns: tuple[str, ...]


def normalize_text(text):
    if not isinstance(text, str) or not text.strip():
        raise CommandError("empty_command", "Nhập câu lệnh hoặc gõ trợ giúp.")
    if len(text) > MAX_COMMAND_LENGTH:
        raise CommandError("command_too_long", "Câu lệnh tối đa 512 ký tự.")
    if any(unicodedata.category(character).startswith("C") for character in text):
        raise CommandError("invalid_command", "Câu lệnh không được chứa ký tự điều khiển.")
    plain = unicodedata.normalize("NFD", text.casefold()).replace("đ", "d")
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return " ".join(plain.split())


class CommandRegistry:
    """Stable capability IDs and anchored patterns; ambiguous input fails closed."""

    def __init__(self, specs=()):
        self._specs = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec):
        if not re.fullmatch(r"[a-z][a-z0-9_.]*", spec.command_id):
            raise ValueError("Command ID must be a stable lowercase identifier.")
        if spec.command_id in self._specs:
            raise ValueError("Command ID already registered: " + spec.command_id)
        if not spec.patterns:
            raise ValueError("A command needs at least one pattern.")
        compiled = tuple(re.compile(pattern) for pattern in spec.patterns)
        self._specs[spec.command_id] = (spec, compiled)

    def describe(self):
        return [
            {
                "id": spec.command_id,
                "description": spec.description,
                "examples": list(spec.examples),
            }
            for spec, _ in self._specs.values()
        ]

    def parse(self, text):
        plain = normalize_text(text)
        if plain.startswith("xem nhap lai sheet "):
            request = self.parse(plain.removeprefix("xem "))
            return replace(request, args={"restore": True, "preview": True})
        if plain.startswith("nhap lai sheet "):
            request = self.parse(plain.removeprefix("nhap lai "))
            if request.command_id != "report.export" or not request.site or not (request.filters or {}).get("done"):
                raise CommandError("invalid_filters", "Nhập lại cần một kho và Done=dd/mm/yyyy, ví dụ: nhập lại sheet VNDL 7 day Done=11/12/2026.")
            return replace(request, args={"restore": True})
        matches = []
        for spec, patterns in self._specs.values():
            for pattern in patterns:
                match = pattern.fullmatch(plain)
                if match:
                    matches.append((spec, match.groupdict()))
                    break
        if not matches:
            raise CommandError(
                "unknown_command", "Chưa hiểu câu lệnh. Gõ trợ giúp để xem các mẫu đang hỗ trợ."
            )
        if len(matches) != 1:
            raise CommandError(
                "ambiguous_command", "Câu lệnh chưa rõ; dùng một mẫu trong trợ giúp."
            )
        spec, values = matches[0]
        site = values.get("site")
        location = values.get("location")
        if location:
            location = location.upper()
            parts = location.split("-")
            if (
                len(location) > 100
                or len(parts) < 6
                or parts[0] not in ("VNDL", "VNDB")
                or not parts[-2].isdigit()
                or not 1 <= int(parts[-2]) <= 12
            ):
                raise CommandError(
                    "invalid_location", "Dùng mã loc đầy đủ của VNDL/VNDB, có tháng từ 1 đến 12."
                )
            site = parts[0]
        done_date = values.get("done_date")
        if done_date:
            try:
                datetime.strptime(done_date, "%d/%m/%Y")
            except ValueError:
                raise CommandError("invalid_date", "Ngày không hợp lệ; dùng dd/mm/yyyy.") from None
        carrier = values.get("return_3pl")
        filters = None
        if values.get("filters"):
            try:
                filters = parse_filters(values["filters"])
            except ValueError as error:
                raise CommandError("invalid_filters", str(error)) from None
        return CommandRequest(
            spec.command_id,
            site.upper() if site and site != "all" else None,
            location,
            done_date,
            carrier.upper() if carrier else None,
            filters,
            values.get("device_id", "").upper() or None,
            {
                "7 ngay": 7,
                "30 ngay": 30,
                "90 ngay": 90,
                "7 day": 7,
                "30 day": 30,
                "90 day": 90,
                "3 thang": 90,
            }.get(values.get("period"), 30),
            (
                {**values, "raw_text": text}
                if spec.command_id.startswith(("ri.qc.", "email.thread", "report.mail_orders"))
                else None
            ),
        )


def default_registry():
    return CommandRegistry(
        (
            CommandSpec(
                "report.mail_orders",
                "Nối đơn WH/SPX từ RI theo Actual Arrival Time vào cột Good của phiếu mail.",
                ("đơn 18/12/2026", "đơn wh 18/12/2026", "đơn spx 18/12/2026", "đơn wh VNDL 18/12/2026"),
                (
                    r"don(?: (?P<route>wh|spx))?(?: (?P<site>vndl|vndb))?(?: (?P<done_date>[0-9]{2}/[0-9]{2}/[0-9]{4}))?",
                    r"don(?: (?P<route>wh|spx))? (?P<done_date>[0-9]{2}/[0-9]{2}/[0-9]{4}) (?P<site>vndl|vndb)",
                ),
            ),
            CommandSpec(
                "ri.qc.replace",
                "Lưu toàn bộ Good/Dame của một SKU.",
                ("qc lưu SPXVN1 123_456 1 0 wh 100 | - | -",),
                (
                    r"qc luu (?P<awb>[a-z0-9][a-z0-9_-]{0,79}) (?P<sku>[0-9]+_[0-9]+) (?P<good>[0-9]+) (?P<damage>[0-9]+) (?P<cause>wh|3pl) (?P<degree>[0-9]+) \| (?P<qc_note>.+) \| (?P<judge_note>.+)",
                ),
            ),
            CommandSpec(
                "ri.qc.remove_order",
                "Xóa đơn chưa chạy khỏi lượt QC.",
                ("qc bỏ SPXVN1",),
                (r"qc bo (?P<awb>[a-z0-9][a-z0-9_-]{0,79})",),
            ),
            CommandSpec(
                "ri.qc.remove_entry",
                "Xóa khai báo SKU chưa chạy.",
                ("qc bỏ SPXVN1 123_456 good",),
                (
                    r"qc bo (?P<awb>[a-z0-9][a-z0-9_-]{0,79}) (?P<sku>[0-9]+_[0-9]+) (?P<kind>good|wh|3pl)",
                ),
            ),
            CommandSpec(
                "ri.qc.status", "Xem lượt QC đang khai báo.", ("qc danh sách",), (r"qc danh sach",)
            ),
            CommandSpec(
                "ri.qc.stop", "Dừng QC trước bước tiếp theo.", ("qc dừng",), (r"qc (?:dung|stop)",)
            ),
            CommandSpec(
                "ri.qc.clear",
                "Xóa lượt khai báo QC chưa chạy hoặc đã hoàn tất.",
                ("qc xóa",),
                (r"qc xoa",),
            ),
            CommandSpec(
                "ri.qc.preview",
                "Xem trước SKU và số lượng vận đơn RI, chưa ghi WMS.",
                ("qc xem VNDL SPXVN01234567890B,SPXVN01234567891B",),
                (
                    r"qc xem (?P<default_good>good )?(?P<site>vndb|vndl) (?P<awbs>[a-z0-9][a-z0-9_-]{0,79}(?:[, ]+[a-z0-9][a-z0-9_-]{0,79})*)",
                ),
            ),
            CommandSpec(
                "ri.qc.resolve",
                "Đối chiếu mã vạch với SKU của một đơn QC đang chờ.",
                ("qc mã SPXVN01234567890B 6977396930331",),
                (
                    r"qc ma (?P<awb>[a-z0-9][a-z0-9_-]{0,79}) (?P<code>[a-z0-9][a-z0-9_.\-/]{0,199})",
                ),
            ),
            CommandSpec(
                "ri.qc.good",
                "Khai báo SKU Good đã kiểm thực tế.",
                ("qc good SPXVN01234567890B 123_456 1",),
                (
                    r"qc good (?P<awb>[a-z0-9][a-z0-9_-]{0,79}) (?P<sku>[0-9]+_[0-9]+) (?P<qty>[0-9]+)",
                ),
            ),
            CommandSpec(
                "ri.qc.damage",
                "Khai báo SKU Dame, nguồn lỗi, mức độ và hai ghi chú.",
                ("qc dame SPXVN01234567890B 123_456 1 wh 100 | Ghi chú QC | Ghi chú Judging",),
                (
                    r"qc dame (?P<awb>[a-z0-9][a-z0-9_-]{0,79}) (?P<sku>[0-9]+_[0-9]+) (?P<qty>[0-9]+) (?P<cause>wh|3pl) (?P<degree>[0-9]+) \| (?P<qc_note>.+) \| (?P<judge_note>.+)",
                ),
            ),
            CommandSpec(
                "ri.qc.run",
                "Chạy QC, Judging và Receiving theo bản xem trước đã khai báo.",
                ("qc chạy RIB00123 RIB00122",),
                (
                    r"qc (?:chay|run) (?P<good_basket>rib[a-z0-9_-]+|-) (?P<dame_basket>rib[a-z0-9_-]+|-)(?: backup (?P<backup_basket>rib[a-z0-9_-]+))?(?: turbo (?P<workers>[135]))?(?: orders (?P<order_ids>[a-z0-9_-]+(?:,[a-z0-9_-]+)*))?",
                ),
            ),
            CommandSpec(
                "ri.rack",
                "Putaway rổ theo SKU, số lượng và location của lượt cập nhật Sheet mới nhất.",
                ("rack RIB00302", "rack VNDB RIB00302"),
                (r"rack (?:(?P<site>vndb|vndl) )?(?P<device_id>[a-z][a-z0-9_-]{1,39})",),
            ),
            CommandSpec(
                "help",
                "Xem các mẫu câu lệnh đang hỗ trợ.",
                ("trợ giúp", "help"),
                (r"(?:tro giup|help)",),
            ),
            CommandSpec(
                "status",
                "Xem chế độ nhận lệnh và kết quả kiểm tra gần nhất.",
                ("trạng thái", "status"),
                (r"(?:trang thai|status)",),
            ),
            CommandSpec(
                "inventory.reconcile_chat",
                "Đối chiếu kho với Google Sheets và hiển thị kết quả ngay tại chat (không gửi SeaTalk).",
                ("xem đối chiếu", "xem đối chiếu VNDB", "xem đối chiếu VNDL"),
                (
                    r"xem (?:doi chieu|gap)(?: (?:ca hai(?: kho)?|2 kho|hai kho))?",
                    r"xem (?:doi chieu|gap) (?P<site>vndb|vndl)",
                ),
            ),
            CommandSpec(
                "inventory.reconcile_all",
                "Đối chiếu VNDB và VNDL; trả kết quả tại chat đang sử dụng.",
                ("check gap", "đối chiếu cả hai", "đối chiếu 2 kho"),
                (
                    r"check gap",
                    r"(?:doi chieu|kiem tra ton|check) (?:ca hai(?: kho)?|2 kho|hai kho|vndb va vndl|vndl va vndb)",
                ),
            ),
            CommandSpec(
                "inventory.reconcile",
                "Đối chiếu Google Sheets với WMS; trả kết quả tại chat đang sử dụng.",
                ("đối chiếu VNDB", "đối chiếu VNDL"),
                (r"(?:doi chieu|kiem tra ton|check) (?P<site>vndb|vndl)",),
            ),
            CommandSpec(
                "location.check",
                "Tra tồn hiện tại tại một loc; hiển thị kết quả trong app.",
                ("check loc VNDB-DWH-01-01-11-01", "kiểm tra vị trí VNDL-DWH-01-01-11-01"),
                (
                    r"(?:check loc|kiem tra (?:vi tri|loc)|tra (?:loc|vi tri)) "
                    r"(?P<location>[a-z0-9_]+(?:-[a-z0-9_]+){5,})",
                ),
            ),
            CommandSpec(
                "handover.compare",
                "Lấy Excel mail SPX Đà Nẵng theo ngày dd/mm/yyyy (mặc định hôm nay), đối soát Total thực nhận.",
                ("đối soát SPX", "đối soát SPX 19/11/2026"),
                (r"doi soat spx(?: (?P<done_date>[0-9]{2}/[0-9]{2}/[0-9]{4}))?",),
            ),
            CommandSpec(
                "handover.confirm",
                "Reply all mail SPX gốc với báo cáo đối soát vừa xem.",
                ("xác nhận gửi mail SPX",),
                (r"xac nhan gui mail spx",),
            ),
            CommandSpec(
                "email.prepare",
                "Điền phiếu Excel VNDB/VNDL từ Google Sheets và chuẩn bị email chờ xác nhận.",
                ("tạo phiếu gửi mail", "gửi mail", "tạo báo cáo mail"),
                (r"(?:tao phieu gui mail|gui mail|tao bao cao mail)",),
            ),
            CommandSpec(
                "email.threads",
                "Tìm luồng báo cáo trong Gmail của bạn, không cần gắn nhãn WH trước.",
                ("tìm luồng mail", "tìm luồng mail 01/12/2026"),
                (r"tim luong mail(?: (?P<done_date>[0-9]{2}/[0-9]{2}/[0-9]{4}))?",),
            ),
            CommandSpec(
                "email.thread_select",
                "Chọn một luồng từ kết quả tìm mail; chưa gửi thư.",
                ("chọn luồng mail 0123456789abcdef",),
                (r"chon luong mail (?P<choice>[a-f0-9]{16})",),
            ),
            CommandSpec(
                "bot.restart",
                "Khởi động lại bot để nạp code đã cập nhật trên máy (qua SeaTalk).",
                ("cập nhật bot", "khởi động lại bot"),
                (r"(?:cap nhat bot|khoi dong lai bot|restart bot)",),
            ),
            CommandSpec(
                "report.export",
                "Lấy RI theo ngày hoặc 7/30/90 day và thêm vào Sheet. Không có điều kiện: Damage, có Box, Location RS/trống; có điều kiện: Damage và chỉ điều kiện đã nhập.",
                (
                    "sheet VNDL 05/12/2026",
                    "xem nhập lại sheet VNDL 7 day Done=11/12/2026",
                    "nhập lại sheet VNDL 7 day Done=11/12/2026",
                    "sheet VNDB 7 day",
                    "sheet ALL 30 day",
                    "sheet VNDL 90 day",
                    "sheet VNDL 05/12/2026 Done=05/12/2026 Return=SPX",
                    "sheet VNDL 7 day Box=RIB00122,RIB00124 Received=06/12/2026",
                    "sheet VNDB 30 day Location=RS,trống Qty=4",
                    "cập nhật sheet",
                    "cập nhật sheet 19/11/2026",
                    "cập nhật sheet VNDB 19/11/2026",
                    "cập nhật sheet 19/11/2026 SPX",
                    "cập nhật sheet 19/11/2026 GHN",
                    "cập nhật sheet quality=Damage box=có loc=RS,trống done=19/11/2026 3pl=SPX",
                    "cập nhật sheet 3pl=GHN",
                    "cập nhật sheet VNDB 7 ngày",
                    "cập nhật sheet VNDL 3 tháng",
                    "cập nhật sheet box=RIB00122,RIB00124 done=19/11/2026 3pl=SPX",
                    "cập nhật sheet VNDL box=RIB00122,RIB00124 Received Time=06/12/2026 3pl=SPX",
                    'cập nhật sheet Status=Done Operator="tên trong file RI"',
                ),
                (
                    r"sheet (?P<site>vndl|vndb|all) (?:(?P<done_date>[0-9]{2}/[0-9]{2}/[0-9]{4})|(?P<period>7 day|30 day|90 day|3 thang))(?: (?P<filters>[^=]+=.*))?",
                    r"(?:cap nhat sheet|cap nhat dame|xuat file|xuat dame|xuat dem|xuat ri)(?: (?P<site>vndl|vndb))? (?P<done_date>[0-9]{2}/[0-9]{2}/[0-9]{4}) (?P<filters>[^=]+=.*)",
                    r"(?:cap nhat sheet|cap nhat dame|xuat file|xuat dame|xuat dem|xuat ri)(?: (?P<site>vndl|vndb))?(?: (?P<done_date>[0-9]{2}/[0-9]{2}/[0-9]{4})(?: (?P<return_3pl>spx|ghn))?)?",
                    r"(?:cap nhat sheet|cap nhat dame|xuat file|xuat dame|xuat dem|xuat ri)(?: (?P<site>vndl|vndb))? (?P<period>7 ngay|30 ngay|90 ngay|7 day|30 day|90 day|3 thang)(?: (?P<filters>[^=]+=.*))?",
                    r"(?:cap nhat sheet|cap nhat dame|xuat file|xuat dame|xuat dem|xuat ri)(?: (?P<site>vndl|vndb))? (?P<filters>[^=]+=.*)",
                ),
            ),
            CommandSpec(
                "email.confirm",
                "Xác nhận gửi email đang chờ kèm phiếu Excel đã điền.",
                ("xác nhận gửi mail",),
                (r"xac nhan gui mail",),
            ),
        )
    )
