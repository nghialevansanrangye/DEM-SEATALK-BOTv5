"""Configure the Excel email report and Gmail API authorization."""

import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot.mail_report import GMAIL_AUTH_SCOPES, _configuration, gmail_token_path  # noqa: E402


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".mail-setup-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def parse_sheet_url(value):
    parsed = None
    try:
        parsed = urlsplit(value.strip())
        match = re.fullmatch(r"/spreadsheets/d/([A-Za-z0-9_-]{20,128})/edit/?", parsed.path)
        params = parse_qs(parsed.query)
        gid = params.get("gid", [""])[0]
        if not gid and parsed.fragment:
            gid = parse_qs(parsed.fragment).get("gid", [""])[0]
    except ValueError:
        match, gid = None, ""
    if (
        parsed is None
        or parsed.scheme != "https"
        or parsed.netloc != "docs.google.com"
        or not match
    ):
        raise ValueError(
            "Cần link Google Sheets dạng https://docs.google.com/spreadsheets/d/.../edit."
        )
    if re.fullmatch(r"\d{1,20}", gid) is None:
        raise ValueError("Link Google Sheets cần có gid của tab cần đọc.")
    return match.group(1), gid


def validate_email(value):
    return (
        isinstance(value, str)
        and len(value) <= 254
        and re.fullmatch(
            r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?",
            value,
        )
        is not None
    )


def _oauth_client(data_dir):
    try:
        token = json.loads((Path(data_dir) / "google-sheet-token.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("Chạy CAU_HINH_SHEET.bat trước để cấp quyền Google Sheets.") from None
    if not isinstance(token, dict) or not all(
        isinstance(token.get(key), str) and token[key] for key in ("client_id", "client_secret")
    ):
        raise ValueError("Không lấy được cấu hình OAuth từ quyền Google Sheets hiện tại.")
    return {
        "installed": {
            "client_id": token["client_id"],
            "client_secret": token["client_secret"],
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }


def authorize_gmail(data_dir, sender, flow_factory=None, session_factory=None):
    token, actual_sender = authorize_gmail_identity(data_dir, flow_factory, session_factory)
    if actual_sender.casefold() != sender.casefold():
        raise ValueError("Tài khoản Gmail vừa cấp quyền không trùng địa chỉ gửi đã nhập.")
    return token


def authorize_gmail_identity(data_dir, flow_factory=None, session_factory=None):
    if flow_factory is None:
        from google_auth_oauthlib.flow import InstalledAppFlow

        flow_factory = InstalledAppFlow.from_client_config
    if session_factory is None:
        from google.auth.transport.requests import AuthorizedSession

        session_factory = AuthorizedSession
    flow = flow_factory(_oauth_client(data_dir), GMAIL_AUTH_SCOPES)
    credentials = flow.run_local_server(
        port=0,
        access_type="offline",
        prompt="consent select_account",
        timeout_seconds=300,
        authorization_prompt_message=None,
    )
    try:
        with session_factory(credentials) as session:
            response = session.get("https://openidconnect.googleapis.com/v1/userinfo", timeout=30)
            response.raise_for_status()
            profile = response.json()
    except Exception:
        raise ValueError("Không xác minh được tài khoản Gmail hoặc quyền gửi mail.") from None
    if (
        not isinstance(profile, dict)
        or not validate_email(profile.get("email"))
        or profile.get("email_verified") is not True
    ):
        raise ValueError("Tài khoản Gmail vừa cấp quyền không trùng địa chỉ gửi đã nhập.")
    return json.loads(credentials.to_json()), profile["email"]


def configure(
    data_dir,
    sheet_url,
    template_path,
    sender,
    recipients,
    subject,
    authorize=authorize_gmail,
    report_defaults=None,
):
    senders = [sender] if isinstance(sender, str) else sender
    if not isinstance(senders, (list, tuple)) or not senders:
        raise ValueError("Cần nhập ít nhất một địa chỉ Gmail gửi đi.")
    senders = [value.strip().casefold() if isinstance(value, str) else value for value in senders]
    if any(not validate_email(value) for value in senders):
        raise ValueError("Có địa chỉ Gmail gửi đi không hợp lệ.")
    if len({value.casefold() for value in senders}) != len(senders):
        raise ValueError("Danh sách Gmail gửi đi có địa chỉ bị lặp.")
    if not isinstance(recipients, (list, tuple)) or not recipients:
        raise ValueError("Cần nhập ít nhất một địa chỉ nhận.")
    if any(not validate_email(value) for value in recipients):
        raise ValueError("Có địa chỉ email nhận không hợp lệ.")
    if len({value.casefold() for value in recipients}) != len(recipients):
        raise ValueError("Danh sách email nhận có địa chỉ bị lặp.")
    if not isinstance(subject, str) or not subject.strip() or len(subject) > 200:
        raise ValueError("Tiêu đề email cần từ 1 đến 200 ký tự.")
    if any(ord(char) < 32 or ord(char) == 127 for char in subject):
        raise ValueError("Tiêu đề email chứa ký tự không hợp lệ.")
    spreadsheet_id, gid = parse_sheet_url(sheet_url)
    template = Path(template_path).expanduser().resolve()
    if not template.is_file() or template.suffix.lower() != ".xlsx":
        raise ValueError("Chọn file mẫu Excel .xlsx đang tồn tại.")
    config = {
        "spreadsheet_id": spreadsheet_id,
        "sheet_gid": gid,
        "vndb_column": "F",
        "vndl_column": "J",
        "template_path": str(template),
        "sender": senders[0],
        "senders": senders,
        "gmail_label": "WH",
        "recipients": list(recipients),
        "subject": subject,
        "sender_policy": "account" if len(senders) == 1 else "monthly_rotation",
    }
    if report_defaults:
        for field in ("vndb_column", "vndl_column", "gmail_label", "excluded_recipients"):
            if field in report_defaults:
                config[field] = report_defaults[field]
    from dem_bot.mail_accounts import activate

    tokens = {address: authorize(data_dir, address) for address in senders}
    return activate(data_dir, config, tokens)


def _token_has_required_scopes(token_path):
    try:
        token = json.loads(Path(token_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(token, dict):
        return False
    scopes = token.get("granted_scopes", token.get("scopes", []))
    if isinstance(scopes, str):
        scopes = scopes.split()
    if not isinstance(scopes, list) or any(not isinstance(scope, str) for scope in scopes):
        return False
    return set(GMAIL_AUTH_SCOPES).issubset(scopes)


def update_senders(data_dir, senders, authorize=authorize_gmail):
    config_path = Path(data_dir) / "email-report.json"
    try:
        raw_config = json.loads(config_path.read_text(encoding="utf-8"))
        current = _configuration(data_dir)
    except (OSError, ValueError):
        raise ValueError("Chưa có cấu hình email. Chạy lại bước cấu hình ban đầu.") from None
    if not isinstance(senders, (list, tuple)) or not senders:
        raise ValueError("Cần giữ lại ít nhất một địa chỉ Gmail gửi đi.")
    senders = [value.strip() if isinstance(value, str) else value for value in senders]
    if any(not validate_email(value) for value in senders):
        raise ValueError("Có địa chỉ Gmail gửi đi không hợp lệ.")
    if len({value.casefold() for value in senders}) != len(senders):
        raise ValueError("Danh sách Gmail gửi đi có địa chỉ bị lặp.")
    for sender in senders:
        token_path = gmail_token_path(data_dir, sender, current["sender"])
        if _token_has_required_scopes(token_path):
            continue
        token = authorize(data_dir, sender)
        atomic_json(token_path, token)
    primary = next(
        (sender for sender in senders if sender.casefold() == current["sender"].casefold()),
        senders[0],
    )
    updated = {
        **raw_config,
        "sender": primary,
        "senders": senders,
        "gmail_label": current["gmail_label"],
    }
    atomic_json(config_path, updated)
    return updated


def main():
    data_dir = ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    try:
        config_path = data_dir / "email-report.json"
        if config_path.is_file():
            current = _configuration(data_dir)
            print("Quản lý các tài khoản Gmail gửi luân phiên theo tháng.")
            print("Nhập danh sách đầy đủ, cách nhau bằng dấu phẩy.")
            print("Tài khoản mới hoặc chưa có quyền gắn label WH sẽ cần đăng nhập và cấp quyền.")
            print("Đang cấu hình: " + ", ".join(current["senders"]))
            raw_senders = input("Danh sách Gmail gửi đi: ").strip()
            senders = [value.strip() for value in raw_senders.split(",") if value.strip()]
            updated = update_senders(data_dir, senders)
            print("Đã lưu danh sách tài khoản Gmail gửi luân phiên:")
            print(", ".join(updated["senders"]))
        else:
            print("Cấu hình gửi phiếu Excel qua Gmail API.")
            print("Mỗi tài khoản sẽ cần đăng nhập Gmail, cấp quyền gửi thư và gắn label WH.")
            print("Chưa có email nào được gửi trong bước cấu hình.")
            sheet_url = input("Link Google Sheets có gid: ").strip()
            template_path = input("Đường dẫn file mẫu .xlsx: ").strip().strip('"')
            raw_senders = input(
                "Các địa chỉ Gmail gửi đi [nhiều tài khoản cách nhau bằng dấu phẩy]: "
            ).strip()
            senders = [value.strip() for value in raw_senders.split(",") if value.strip()]
            raw_recipients = input(
                "Email nhận thử nghiệm [nhiều email cách nhau bằng dấu phẩy]: "
            ).strip()
            recipients = [value.strip() for value in raw_recipients.split(",") if value.strip()]
            subject = "Team FD xác nhận số đơn hàng đã nhận bàn giao ngày {date}"
            configure(data_dir, sheet_url, template_path, senders, recipients, subject)
    except Exception as error:
        print(str(error))
        return 1
    print("Đã lưu cấu hình Gmail cục bộ.")
    print("Mỗi tháng dùng một tài khoản gửi; tài khoản sẽ luân phiên theo tháng.")
    print("Bot Reply all vào luồng tháng hiện tại trong WH; chưa có thì tạo luồng mới và gắn WH.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
