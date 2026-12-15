"""Registry-driven conversational capabilities and operand checks."""

import re

from .commands import normalize_text


SEND_ACTIONS = frozenset({'email.confirm', 'handover.confirm'})


KNOWLEDGE_GUIDANCE = (
    "Bạn cũng trả lời kiến thức phổ thông, giải thích Excel, dịch và soạn nội dung theo yêu cầu. "
    "Câu hỏi kiến thức, hỏi cách làm hay nhờ viết bản nháp: command phải rỗng; trả lời trong question, không hỏi xác nhận. "
    "Chỉ sinh command khi người dùng thực sự nhờ DEM thao tác. Hỏi 'gửi mail là gì' không phải nhờ gửi mail. "
    "Không có truy cập Internet hoặc công cụ tra cứu trong lượt này: không nói đã tìm kiếm, không bịa nguồn hay thông tin mới nhất. "
    "Không biết hoặc thiếu căn cứ thì nói rõ và hỏi thêm. SOP nội bộ và dữ liệu kho chỉ được giải thích từ thông tin người dùng cung cấp; không bịa quy định công ty. "
    "Kiến thức của model có thể sai; với thông tin y tế, pháp lý, tài chính cần nêu giới hạn và khuyên kiểm chứng nguồn chuyên môn. "
    "Giữ câu trả lời trong 1500 ký tự; nếu chủ đề dài, tóm tắt rồi hỏi người dùng muốn đi sâu phần nào. "
)


def is_explanation(text):
    value = normalize_text(text)
    return bool(re.search(r'\b(la gi|nghia la gi|giai thich|huong dan|cach dung|cach su dung|viet mau|soan mau|dich sang)\b', value))


def capabilities(registry):
    # Sending is unlocked by a prepared result, never by model output alone.
    return frozenset(item['id'] for item in registry.describe()) - SEND_ACTIONS


def validate_operands(request, evidence):
    """Identifiers and QC declarations must come from the user's own words."""
    args = request.args or {}
    required_intents = {
        'ri.qc.clear': r'\b(xoa|don sach|bo het)\b',
        'ri.qc.remove_order': r'\b(xoa|bo|loai)\b',
        'ri.qc.remove_entry': r'\b(xoa|bo|loai)\b',
        'ri.qc.run': r'\b(chay|thuc hien|bat dau)\b',
        'bot.restart': r'\b(khoi dong lai|cap nhat bot|restart)\b',
        'ri.rack': r'\b(rack|putaway|cat hang|len ke)\b',
    }
    if request.command_id in required_intents and not re.search(required_intents[request.command_id], evidence):
        raise ValueError('Unstated action')
    for field in ('awb', 'sku', 'code', 'good_basket', 'dame_basket', 'choice'):
        value = args.get(field)
        if value and value != '-':
            if not re.search(r'(?<![a-z0-9_-])' + re.escape(str(value).lower()) + r'(?![a-z0-9_-])', evidence):
                raise ValueError('Unstated identifier')
    if request.device_id and request.device_id.lower() not in evidence.split():
        raise ValueError('Unstated basket')
    for field in ('qc_note', 'judge_note'):
        value = args.get(field)
        if value and value != '-' and normalize_text(value) not in evidence:
            raise ValueError('Unstated note')
    if args.get('cause') and args['cause'] not in evidence.split():
        raise ValueError('Unstated cause')
    if args.get('awbs'):
        for value in re.split(r'[, ]+', args['awbs']):
            if value and value not in evidence:
                raise ValueError('Unstated shipment')
