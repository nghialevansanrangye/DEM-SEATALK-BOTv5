"""Desktop setup jobs; credentials never leave the backend."""

import json
from pathlib import Path
import threading
from .google_client import bundled_client, client_path
from .team_report import defaults_path


def _sheet_failure(error):
    """Explain known local failure categories without exposing OAuth/server bodies."""
    code = getattr(error, "code", None)
    explanations = {
        400: "Yêu cầu đọc Sheet không hợp lệ (HTTP 400). Kiểm tra nguồn Sheet và tên tab.",
        401: "Google không chấp nhận phiên đã cấp (HTTP 401). Kết nối lại và chọn đúng tài khoản.",
        403: "Google từ chối đọc Sheet (HTTP 403). Kiểm tra quyền của tài khoản được chọn, Google Sheets API và chính sách Google Workspace.",
        404: "Không tìm thấy hoặc không được truy cập Sheet (HTTP 404). Kiểm tra đúng link Sheet và quyền của tài khoản được chọn.",
        429: "Google đang giới hạn lượt đọc (HTTP 429). Chờ rồi kết nối lại.",
        500: "Google Sheets gặp lỗi dịch vụ (HTTP 500). Thử lại sau.",
        503: "Google Sheets tạm thời không xử lý được yêu cầu (HTTP 503). Thử lại sau.",
    }
    known_reasons = {
        "Tổng dữ liệu các tab vượt giới hạn dung lượng.": "Dữ liệu Sheet vượt giới hạn tải lúc thiết lập; chưa đủ căn cứ kết luận tài khoản thiếu quyền.",
        "Tổng số dòng các tab vượt giới hạn.": "Số dòng Sheet vượt giới hạn lúc thiết lập; chưa đủ căn cứ kết luận tài khoản thiếu quyền.",
        "Không tìm thấy tab dữ liệu kiểm kê của kho đang chọn.": "Đã đọc danh sách tab nhưng không tìm thấy tab kiểm kê của kho. Kiểm tra nguồn Sheet và tên tab.",
        "Chưa đọc được quyền Google đã lưu; cấp quyền đọc Sheet lại.": "Không đọc được thông tin cấp quyền Google vừa tạo. Kết nối lại Google Sheet.",
        "Không lưu được quyền Google sau khi đọc Sheet.": "Đã đọc Sheet nhưng không lưu được phiên trên máy. Kiểm tra quyền ghi thư mục dữ liệu.",
    }
    detail = explanations.get(code) if type(code) is int else None
    detail = detail or known_reasons.get(getattr(error, "reason", ""))
    site = getattr(error, "setup_site", None)
    prefix = f"Kho {site}: " if site in ("VNDL", "VNDB") else ""
    return prefix + (
        detail
        or "Chưa đọc được dữ liệu Sheet. Kiểm tra mạng và mở đúng Sheet bằng tài khoản vừa chọn."
    )


class Settings:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.lock = threading.Lock()
        self.state = {"running": False, "message": ""}
        self.phase = "Khởi tạo kết nối Google"

    def save_sources(self, values):
        from .source_settings import save

        if not isinstance(values, dict):
            return {"ok": False, "message": "Thông tin nguồn Sheet không hợp lệ."}
        with self.lock:
            if self.state["running"]:
                return {
                    "ok": False,
                    "message": "Chờ bước kết nối hiện tại hoàn tất trước khi đổi nguồn Sheet.",
                }
            try:
                return save(self.directory, values)
            except ValueError as error:
                return {"ok": False, "message": str(error)}

    def status(self):
        with self.lock:
            state = dict(self.state)
        state.update(
            ok=True,
            shared_oauth=bundled_client().is_file(),
            shared_report=defaults_path().is_file(),
            configured={
                name: (self.directory / filename).is_file()
                for name, filename in {
                    "sheet": "bot.json",
                    "sheet_write": "google-sheet-write-token.json",
                    "email": "email-report.json",
                    "seatalk": "seatalk.json",
                }.items()
            },
        )
        return state

    def start(self, kind, values):
        if kind not in ("sheet", "sheet_write", "email", "email_team") or not isinstance(
            values, dict
        ):
            return {"ok": False, "message": "Thiết lập không hợp lệ."}
        error = self._validate(kind, values)
        if error:
            return {"ok": False, "message": error}
        with self.lock:
            if self.state["running"]:
                return {
                    "ok": False,
                    "message": "Một bước thiết lập đang chạy. Hãy hoàn tất bước đó trước.",
                }
            self.state = {
                "running": True,
                "message": "Đang kết nối. Hoàn tất cấp quyền trong trình duyệt.",
            }
        threading.Thread(target=self._run, args=(kind, dict(values)), daemon=True).start()
        return {"ok": True}

    def _validate(self, kind, values):
        if kind == "sheet":
            value = values.get("oauth_path")
            if not value and not bundled_client().is_file():
                return "Chọn file cấu hình Google OAuth Desktop (.json)."
            path = client_path(value)
            if path.suffix.lower() != ".json" or not path.is_file():
                return "Không tìm thấy file JSON. Kiểm tra lại đường dẫn đã nhập."
        elif not (self.directory / "google-sheet-token.json").is_file():
            return "Kết nối Google Sheet trước khi thực hiện bước này."
        if kind == "email_team" and not defaults_path().is_file():
            return "Bản ứng dụng chưa có cấu hình báo cáo chung."
        if kind == "email":
            from scripts.setup_mail_report import parse_sheet_url, validate_email

            try:
                parse_sheet_url(str(values.get("sheet_url", "")))
            except ValueError:
                return "Link Google Sheet phải có mã tab gid. Sao chép link từ tab cần dùng."
            if not validate_email(values.get("sender")):
                return "Nhập địa chỉ Gmail gửi báo cáo hợp lệ."
            recipients = values.get("recipients")
            if (
                not isinstance(recipients, list)
                or not recipients
                or any(not validate_email(x) for x in recipients)
            ):
                return "Nhập ít nhất một email nhận hợp lệ, mỗi địa chỉ một dòng."
            if len({x.casefold() for x in recipients}) != len(recipients):
                return "Danh sách người nhận đang có địa chỉ bị trùng."
            subject = values.get("subject")
            if (
                not isinstance(subject, str)
                or not subject.strip()
                or len(subject) > 200
                or any(ord(c) < 32 for c in subject)
            ):
                return "Tiêu đề báo cáo cần từ 1 đến 200 ký tự và không xuống dòng."
            template = values.get("template_path")
            if not isinstance(template, str) or not template.strip():
                return "Nhập đường dẫn file mẫu Excel (.xlsx)."
            path = Path(template.strip().strip('"'))
            if path.suffix.lower() != ".xlsx" or not path.is_file():
                return "Không tìm thấy file mẫu Excel. Kiểm tra đường dẫn .xlsx."
            values["template_path"] = str(path)
        return None

    def _run(self, kind, values):
        try:
            self._configure(kind, values)
            message = "Đã lưu cấu hình. Không gửi email hay dữ liệu thử."
        except Exception as error:
            from .sheet_source import SheetSourceError

            # OAuth exceptions may contain tokens or server response bodies.
            message = f"{self.phase} thất bại ({type(error).__name__}). "
            if isinstance(error, SheetSourceError):
                message += _sheet_failure(error)
                if kind == "sheet":
                    message += " Chưa thay quyền Google và cấu hình Sheet đang lưu."
            elif isinstance(error, (ImportError, ModuleNotFoundError)):
                message += "Bản ứng dụng thiếu thành phần đăng nhập. Cần cập nhật bản cài đặt."
            elif self.phase == "Đọc file OAuth Desktop":
                message += "Kiểm tra file JSON OAuth Desktop đã chọn."
            elif self.phase == "Mở trình duyệt và chờ cấp quyền Google":
                message += "Kiểm tra trình duyệt và hoàn tất đăng nhập Google, rồi thử lại."
            else:
                message += "Kiểm tra kết nối mạng và quyền truy cập Sheet chung, rồi thử lại."
        with self.lock:
            self.state = {"running": False, "message": message}

    def _configure(self, kind, values):
        self.phase = "Nạp thành phần đăng nhập Google"
        from scripts.setup_sheet import atomic_json, configure

        if kind == "sheet":
            from google_auth_oauthlib.flow import InstalledAppFlow
            from .sheet_source import SCOPES

            path = client_path(values.get("oauth_path"))
            if not path.is_file() or path.suffix.lower() != ".json":
                raise ValueError("OAuth file required")
            self.phase = "Đọc file OAuth Desktop"
            flow = InstalledAppFlow.from_client_secrets_file(str(path), SCOPES)
            self.phase = "Mở trình duyệt và chờ cấp quyền Google"
            creds = flow.run_local_server(
                port=0,
                access_type="offline",
                prompt="consent select_account",
                timeout_seconds=300,
                authorization_prompt_message=None,
            )
            self.phase = "Kiểm tra quyền đọc Sheet VNDL và VNDB"
            configure(
                self.directory, True, ["VNDL", "VNDB"], candidate_token=json.loads(creds.to_json())
            )
        elif kind == "sheet_write":
            from google_auth_oauthlib.flow import InstalledAppFlow
            from google.auth.transport.requests import AuthorizedSession
            from scripts.setup_mail_report import _oauth_client
            from .ri_sheet import WRITE_SCOPES
            from .source_settings import sheet_id as configured_sheet_id

            flow = InstalledAppFlow.from_client_config(_oauth_client(self.directory), WRITE_SCOPES)
            creds = flow.run_local_server(
                port=0, access_type="offline", prompt="consent select_account", timeout_seconds=300
            )
            with AuthorizedSession(creds) as session:
                response = session.get(
                    "https://sheets.googleapis.com/v4/spreadsheets/"
                    + configured_sheet_id(self.directory),
                    params={"fields": "spreadsheetId"},
                    timeout=30,
                )
                response.raise_for_status()
            atomic_json(
                self.directory / "google-sheet-write-token.json", json.loads(creds.to_json())
            )
        elif kind == "email_team":
            from .team_report import configure as configure_team

            self.phase = "Kết nối Gmail Shopee và lưu cấu hình báo cáo chung"
            configure_team(self.directory)
        else:
            from scripts.setup_mail_report import configure as configure_mail

            configure_mail(
                self.directory,
                values.get("sheet_url", ""),
                values.get("template_path", ""),
                values.get("sender", ""),
                values.get("recipients", []),
                values.get("subject", ""),
            )
