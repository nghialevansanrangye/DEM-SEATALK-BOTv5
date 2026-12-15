"""Conservative natural-language adapter; business handlers remain unchanged."""

from datetime import datetime, timedelta, timezone
import re

from .commands import CommandError, normalize_text

ALLOWED_AI = frozenset({
    "help", "status", "email.prepare", "email.threads", "handover.compare",
    "inventory.reconcile", "inventory.reconcile_all", "location.check", "report.export",
})


class ReviewRequired(CommandError):
    def __init__(self, command):
        self.command = command
        super().__init__(
            "review_required",
            f"Tôi hiểu yêu cầu là: {command}\nTrả lời 'đúng' trong cùng luồng để chạy. Hết hạn sau 5 phút.",
        )


def local_day():
    return datetime.now(timezone(timedelta(hours=7))).date()


def natural_text(text, today=None):
    """Only lossless aliases and explicit relative dates; never discard clauses."""
    value = normalize_text(text)
    today = today or local_day()
    for phrase, days in (("hom kia", 2), ("hom qua", 1), ("hom nay", 0)):
        value = re.sub(r"\b" + phrase + r"\b", (today - timedelta(days=days)).strftime("%d/%m/%Y"), value)
    value = re.sub(r"\bkho (?:l|vndl)\b", "vndl", value)
    value = re.sub(r"\bkho (?:b|vndb)\b", "vndb", value)
    value = re.sub(r"\bsheet l\b", "sheet vndl", value)
    value = re.sub(r"\bsheet b\b", "sheet vndb", value)
    value = re.sub(r"^(?:(?:ban|bot) (?:hay |vui long )?|hay |vui long )", "", value)
    value = re.sub(r" (?:giup toi|cho toi|giup minh|nhe|nha|voi)[.!?]*$", "", value)
    value = re.sub(r"^(?:do|day|dua du lieu len|cap nhap) sheet\b", "cap nhat sheet", value)
    value = re.sub(r"^check gap (vndl|vndb)\b", r"doi chieu \1", value)
    value = re.sub(r"^(?:kiem tra|doi chieu) (?:mail )?spx\b", "doi soat spx", value)
    value = re.sub(r"^gui (?:email|mail) (?:bao cao |wh )?spx\b", "doi soat spx", value)
    value = re.sub(r"^gui (?:email|mail) (?:bao cao wh|wh)$", "tao phieu gui mail", value)
    value = re.sub(r"^gui email$", "gui mail", value)
    value = re.sub(r"\bngay (?=\d{2}/\d{2}/\d{4})", "", value)
    return value.strip()


def eligible(text):
    try:
        plain = normalize_text(text)
    except CommandError:
        return False
    return bool(re.search(r"\b(mail|email|bao cao|sheet|ri|qc|rack|spx|gap|ton|doi soat|trang thai|tro giup)\b", plain))


def looks_like_request(text):
    """Reject incidental mentions of a keyword in a group conversation."""
    try:
        plain = normalize_text(text)
    except CommandError:
        return False
    return bool(re.match(
        r"^(?:(?:ban|bot) )?(?:(?:hay|vui long) )?"
        r"(?:check|doi|kiem|tra|cap|sheet|do|day|dua|gui|tao|lam|tim|lay|xuat|"
        r"help|tro|trang|bao|mail|email|qc|ri|rack|spx)\b", plain,
    )) and eligible(text)


def _clarify(message):
    raise CommandError("clarification_required", message)


def resolve(text, registry, interpreter=None, today=None):
    """Exact commands always win. Unknown text alone can reach the AI adapter."""
    if normalize_text(text) in {"rack vndl", "rack vndb"}:
        _clarify("Bạn chưa nhập mã rổ. Ví dụ: rack VNDL RIB00302 hoặc rack VNDB RIB00302. Chưa thực hiện rack.")
    try:
        return text, registry.parse(text)
    except CommandError as error:
        if error.code != "unknown_command":
            raise
        original_error = error
    normalized = natural_text(text, today)
    # Negation, alternatives and compound requests require clarification.
    if re.search(r"\b(khong|dung|chua|khoan|hoac|ngoai tru|sau do|roi|dong thoi|va)\b|[;\n]", normalized):
        raise original_error
    if normalized in {"rack", "rack vndl", "rack vndb"}:
        _clarify(
            "Bạn muốn rack rổ nào? Hãy nhập cả kho và mã rổ, ví dụ: rack VNDL RIB00302 "
            "hoặc rack VNDB RIB00302. Rack dùng SKU, số lượng và location của lượt cập nhật Sheet mới nhất. "
            "Chưa thực hiện rack."
        )
    try:
        request = registry.parse(normalized)
    except CommandError as error:
        if error.code != "unknown_command":
            raise
    else:
        if request.command_id in ALLOWED_AI:
            return normalized, request
        _clarify("Thao tác này cần dùng lệnh xác nhận hoặc nút thao tác hiện có trong DEM.")
    if normalized in ("gui bao cao", "gui thu", "gui mail bao cao"):
        _clarify("Bạn muốn gửi báo cáo WH hay đối soát SPX? Ví dụ: gửi mail WH / gửi mail SPX hôm qua.")
    if not looks_like_request(text):
        raise original_error
    # A model must never reinterpret opaque filters, damage details or QC scans.
    if "=" in normalized or re.search(r"\b(qc|ri|rack)\b", normalized):
        _clarify("Câu này có mã hoặc bộ lọc cần giữ nguyên; hãy dùng mẫu lệnh trong trợ giúp.")
    if interpreter is None:
        from .command_ai import interpret

        interpreter = interpret
    catalog = [item for item in registry.describe() if item["id"] in ALLOWED_AI]
    answer = interpreter(text, catalog, today or local_day())
    if answer is None:
        raise original_error
    if not isinstance(answer, dict) or set(answer) != {"command", "question"}:
        _clarify("Chưa xác định chắc yêu cầu. Hãy nêu chức năng, kho và ngày cần xử lý.")
    command, question = answer["command"], answer["question"]
    if not isinstance(command, str) or not isinstance(question, str) or len(question) > 300:
        _clarify("Phản hồi AI không hợp lệ; chưa thực hiện thao tác.")
    if question or not command:
        # Do not relay untrusted model instructions or links.
        _clarify("Bạn hãy nói rõ loại báo cáo/chức năng, kho và ngày cần xử lý; chưa chạy yêu cầu này.")
    try:
        request = registry.parse(command)
    except CommandError:
        _clarify("AI chưa chuyển được yêu cầu thành lệnh hợp lệ; chưa thực hiện thao tác.")
    if request.command_id not in ALLOWED_AI:
        _clarify("AI không được tự xác nhận gửi mail, chạy QC, rack hoặc xóa dữ liệu.")
    canonical = normalize_text(command)
    # Every numeric operand must survive translation, including dates, box IDs and quantities.
    if sorted(re.findall(r"\d+", normalized)) != sorted(re.findall(r"\d+", canonical)):
        _clarify("Ngày, mã hoặc số lượng chưa khớp với yêu cầu; vui lòng ghi rõ lại.")
    sites = set(re.findall(r"\bvnd[bl]\b", normalized))
    if sites != set(re.findall(r"\bvnd[bl]\b", canonical)):
        _clarify("Chưa xác định đúng kho; bạn muốn VNDL, VNDB hay cả hai?")
    if request.command_id == "location.check":
        locations = re.findall(r"\bvnd[bl]-[a-z0-9_-]+\b", normalized)
        if locations != [request.location.lower()]:
            _clarify("Mã location chưa khớp chính xác; chưa tra cứu.")
    if request.command_id == "report.export" and not sites:
        _clarify("Bạn muốn cập nhật Sheet VNDL hay VNDB?")
    if "=" in canonical:
        _clarify("AI không được tự thêm điều kiện lọc; hãy ghi rõ Tên cột=giá trị.")
    if "spx" in normalized and request.command_id != "handover.compare":
        _clarify("Yêu cầu SPX chưa được hiểu đúng; chưa thực hiện thao tác.")
    if request.command_id == "email.prepare" and not re.search(r"\bwh\b", normalized):
        _clarify("Bạn muốn chuẩn bị mail báo cáo WH hay đối soát SPX?")
    if re.search(r"\b(sheet|ri)\b", normalized) and request.command_id != "report.export":
        _clarify("Yêu cầu cập nhật Sheet/RI chưa được hiểu đúng; chưa thực hiện thao tác.")
    if re.search(r"\b(gap|ton)\b", normalized) and request.command_id not in {
        "inventory.reconcile", "inventory.reconcile_all", "location.check"
    }:
        _clarify("Yêu cầu đối chiếu tồn chưa được hiểu đúng; chưa thực hiện thao tác.")
    # AI only drafts/reads directly. WMS or Sheet writes and SeaTalk reports need
    # a human review of the translated canonical command.
    if request.command_id in {"inventory.reconcile", "inventory.reconcile_all", "report.export"}:
        raise ReviewRequired(command)
    return command, request
