"""Mail domain errors, shared without importing Gmail or workbook code."""


class MailReportError(ValueError):
    """Fixed local messages safe to show in the bot UI."""


class MailDeliveryUncertain(MailReportError):
    """Gmail may have accepted the message, so retrying could send a duplicate."""


class MailPreviewChanged(MailReportError):
    def __init__(self, preview):
        self.preview = preview
        super().__init__("Luồng hoặc To/CC đã thay đổi. Chưa gửi thư; kiểm tra bản xem trước mới.")
