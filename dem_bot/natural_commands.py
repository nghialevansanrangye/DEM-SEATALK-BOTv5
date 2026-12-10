"""Conservative natural-language adapter; business handlers remain unchanged."""

from datetime import datetime, timedelta, timezone
import re

from .commands import CommandError, normalize_text

ALLOWED_AI = frozenset({
    "help", "status", "email.prepare", "email.threads", "handover.compare",
    "inventory.reconcile", "inventory.reconcile_all", "location.check", "report.export",
})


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
    value = re.sub(r"^(?:ban |bot )?(?:hay |vui long )", "", value)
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
    return bool(re.search(r"\b(mail|email|sheet|ri|qc|spx|gap|ton|doi soat|trang thai|tro giup)\b", plain))


def _clarify(message):
    raise CommandError("clarification_required", message)


def resolve(text, registry, interpreter=None, today=None):
    """Exact commands always win. Unknown text alone can reach the AI adapter."""
    try:
        return text, registry.parse(text)
    except CommandError as error:
        if error.code != "unknown_command":
            raise
        original_error = error
    normalized = natural_text(text, today)
    # Negation, alternatives and compound requests require clarification.
    if re.search(r"\b(khong|dung|chua|khoan|hoac|ngoai tru)\b|[;\n]", normalized):
        raise original_error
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
    if not eligible(text):
        raise original_error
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
    if request.command_id == "report.export" and not sites:
        _clarify("Bạn muốn cập nhật Sheet VNDL hay VNDB?")
    # Explicit filter text is opaque: an AI must not drop, add or reinterpret conditions.
    if "=" in normalized or "=" in canonical:
        left = re.search(r"\S+(?: \S+)*=.*", normalized)
        right = re.search(r"\S+(?: \S+)*=.*", canonical)
        if not left or not right or normalized.split("=", 1)[1] != canonical.split("=", 1)[1]:
            _clarify("Bộ lọc chưa được giữ nguyên; hãy ghi điều kiện dạng Tên cột=giá trị.")
        # Require the full filter expression to appear literally in the user's text.
        filter_start = canonical.rfind(" ", 0, canonical.index("=")) + 1
        if canonical[filter_start:] not in normalized:
            _clarify("Tên bộ lọc chưa khớp; chưa thực hiện thao tác.")
    # AI interpretations are reviewable; rerunning the shown canonical command uses
    # normal channel permissions and existing confirmation flows, without a bypass token.
    _clarify(f"Tôi hiểu yêu cầu là: {command}\nGửi lại lệnh trên để thực hiện đúng nội dung này.")
