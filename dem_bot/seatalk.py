"""Outbound SeaTalk notifications for one configured person or group."""

import base64
import json
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

BASE = "https://openapi.seatalk.io"
TOKEN_PATH = "/auth/app_access_token"
LOOKUP_PATH = "/contacts/v2/get_employee_code_with_email"
SEND_PATH = "/messaging/v2/single_chat"
GROUP_SEND_PATH = "/messaging/v2/group_chat"
SERVICE = "DEM-TOOL SeaTalk"
MAX_RESPONSE_BYTES = 256 * 1024
MAX_MESSAGE_BYTES = 1800
# SeaTalk file content limit is 5 MB AFTER Base64 encoding.
MAX_FILE_ENCODED_BYTES = 5_000_000
_ID = re.compile(r"[A-Za-z0-9_.-]{1,256}")
_GROUP_ID = re.compile(r"[A-Za-z0-9_+/=-]{1,512}")
_THREAD_ID = re.compile(r"[A-Za-z0-9_+/=.-]{1,512}")


class SeaTalkError(ValueError):
    def __init__(self, message, delivery_unknown=False):
        self.delivery_unknown = delivery_unknown
        super().__init__(message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _identifier(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def valid_thread_id(value):
    return isinstance(value, str) and _THREAD_ID.fullmatch(value) is not None


class Client:
    def __init__(self, app_id, app_secret, opener=None):
        if not _identifier(app_id) or not isinstance(app_secret, str) or not app_secret.strip():
            raise SeaTalkError("App ID hoặc App Secret SeaTalk chưa hợp lệ.")
        self._app_id, self._secret = app_id, app_secret
        self._opener = opener or build_opener(NoRedirect())
        self._token = None

    def _post(self, path, payload, authenticated=True, delivery=False):
        operation = {
            TOKEN_PATH: "lấy mã truy cập",
            LOOKUP_PATH: "tìm nhân viên theo email",
            SEND_PATH: "gửi tin nhắn riêng",
            GROUP_SEND_PATH: "gửi tin nhắn vào nhóm",
        }[path]
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if authenticated:
            headers["Authorization"] = "Bearer " + self._access_token()
        request = Request(
            BASE + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=30) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise SeaTalkError("Phản hồi SeaTalk vượt giới hạn.", delivery)
            result = json.loads(body)
        except HTTPError as error:
            code = error.code
            error.close()
            raise SeaTalkError(
                "SeaTalk trả HTTP "
                + str(code)
                + " khi "
                + operation
                + ". Kiểm tra quyền và phạm vi sử dụng bot.",
                delivery,
            ) from None
        except (URLError, TimeoutError, ConnectionError, OSError):
            raise SeaTalkError(
                "Không xác nhận được kết nối SeaTalk. Không tự gửi lại để tránh trùng tin.",
                delivery,
            ) from None
        except (UnicodeError, json.JSONDecodeError):
            raise SeaTalkError("SeaTalk không trả JSON hợp lệ.", delivery) from None
        if not isinstance(result, dict) or type(result.get("code")) is not int:
            raise SeaTalkError("Cấu trúc phản hồi SeaTalk không hợp lệ.", delivery)
        if result["code"] != 0:
            raise SeaTalkError(
                "SeaTalk từ chối "
                + operation
                + ", mã "
                + str(result["code"])
                + ". Kiểm tra App ID/Secret, quyền bot và phạm vi người nhận."
            )
        return result

    def _access_token(self):
        if self._token is None:
            result = self._post(
                TOKEN_PATH,
                {"app_id": self._app_id, "app_secret": self._secret},
                authenticated=False,
            )
            token = result.get("app_access_token")
            if (
                not isinstance(token, str)
                or not token
                or any(ord(c) < 33 or ord(c) > 126 for c in token)
            ):
                raise SeaTalkError("SeaTalk chưa cấp mã truy cập hợp lệ.")
            self._token = token
        return self._token

    def lookup_employee(self, email):
        if not isinstance(email, str) or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            raise SeaTalkError("Email người nhận SeaTalk không hợp lệ.")
        result = self._post(LOOKUP_PATH, {"emails": [email]})
        employees = result.get("employees", result.get("results"))
        if not isinstance(employees, list):
            raise SeaTalkError(
                "SeaTalk không trả danh sách mã nhân viên. Kiểm tra quyền Get Employee Code with Email."
            )
        matches = [
            entry
            for entry in employees
            if isinstance(entry, dict)
            and isinstance(entry.get("email"), str)
            and entry["email"].casefold() == email.casefold()
            and entry.get("exists") is not False
            and _identifier(entry.get("employee_code"))
        ]
        if len(matches) != 1:
            raise SeaTalkError(
                "Chưa xác định duy nhất tài khoản nhận SeaTalk từ email. Kiểm tra email và phạm vi nhân viên của ứng dụng."
            )
        return matches[0]["employee_code"]

    @staticmethod
    def _message(text):
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text.encode("utf-8")) > MAX_MESSAGE_BYTES
        ):
            raise SeaTalkError("Nội dung tin SeaTalk rỗng hoặc vượt giới hạn.")
        return {"tag": "text", "text": {"content": text}}

    def send_text(self, employee_code, text):
        if not _identifier(employee_code):
            raise SeaTalkError("Employee code người nhận SeaTalk không hợp lệ.")
        return self._post(
            SEND_PATH,
            {"employee_code": employee_code, "message": self._message(text)},
            delivery=True,
        )

    def send_group_text(self, group_id, text, thread_id=None):
        if not isinstance(group_id, str) or _GROUP_ID.fullmatch(group_id) is None:
            raise SeaTalkError("Group ID SeaTalk không hợp lệ.")
        if thread_id is not None and not valid_thread_id(thread_id):
            raise SeaTalkError("Thread ID SeaTalk không hợp lệ.")
        payload = {"group_id": group_id, "message": self._message(text)}
        if thread_id is not None:
            payload["message"]["thread_id"] = thread_id
        return self._post(
            GROUP_SEND_PATH,
            payload,
            delivery=True,
        )

    def send_file(self, config, filename, content, thread_id=None):
        if (
            not isinstance(filename, str)
            or not 1 <= len(filename) <= 100
            or not re.fullmatch(r"[A-Za-z0-9_.-]+\.xlsx", filename)
            or not isinstance(content, bytes)
        ):
            raise SeaTalkError("Tên hoặc nội dung file SeaTalk không hợp lệ.")
        if not 10 <= 4 * ((len(content) + 2) // 3) <= MAX_FILE_ENCODED_BYTES:
            raise SeaTalkError(
                "File vượt giới hạn SeaTalk 5 MB sau mã hóa; bản Excel đã lưu trong data/ri-reports."
            )
        message = {
            "tag": "file",
            "file": {"filename": filename, "content": base64.b64encode(content).decode("ascii")},
        }
        if config.get("mode", "single") == "group":
            if not isinstance(config.get("group_id"), str) or not _GROUP_ID.fullmatch(
                config["group_id"]
            ):
                raise SeaTalkError("Group ID SeaTalk không hợp lệ.")
            if thread_id is not None:
                if not valid_thread_id(thread_id):
                    raise SeaTalkError("Thread ID SeaTalk không hợp lệ.")
                message["thread_id"] = thread_id
            path, target = GROUP_SEND_PATH, {"group_id": config["group_id"]}
        else:
            if thread_id is not None or not _identifier(config.get("employee_code")):
                raise SeaTalkError("Người nhận file SeaTalk không hợp lệ.")
            path, target = SEND_PATH, {"employee_code": config["employee_code"]}
        return self._post(path, {**target, "message": message}, delivery=True)


def load_config(data_dir):
    path = Path(data_dir) / "seatalk.json"
    if not path.exists():
        return None
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise SeaTalkError(
            "Cấu hình SeaTalk không đọc được; chạy lại CAU_HINH_SEATALK.bat."
        ) from None
    if not isinstance(config, dict):
        raise SeaTalkError("Cấu hình SeaTalk không hợp lệ.")
    if not config.get("enabled"):
        return None
    mode = config.get("mode", "single")
    if not _identifier(config.get("app_id")):
        raise SeaTalkError("App ID trong cấu hình SeaTalk không hợp lệ.")
    if mode == "single":
        valid = _identifier(config.get("employee_code")) and not config.get("group_id")
    elif mode == "group":
        group_id = config.get("group_id")
        valid = (
            isinstance(group_id, str)
            and _GROUP_ID.fullmatch(group_id) is not None
            and not config.get("employee_code")
        )
    else:
        valid = False
    if not valid:
        raise SeaTalkError(
            "Cấu hình SeaTalk phải chọn đúng một nơi nhận: employee code hoặc Group ID."
        )
    return config


def read_secret(app_id):
    try:
        from keyring.backends.Windows import WinVaultKeyring

        secret = WinVaultKeyring().get_password(SERVICE, app_id)
    except Exception:
        raise SeaTalkError("Không đọc được App Secret từ Windows Credential Manager.") from None
    if not secret:
        raise SeaTalkError("Chưa lưu App Secret SeaTalk; chạy CAU_HINH_SEATALK.bat.")
    return secret


def notification_text(subject, text):
    body = (subject + "\n" + text).encode("utf-8")
    if len(body) > MAX_MESSAGE_BYTES:
        body = (
            body[: MAX_MESSAGE_BYTES - 3].decode("utf-8", errors="ignore").encode("utf-8") + b"..."
        )
    return body.decode("utf-8")


def send_notification(data_dir, subject, text, *, group_id=None, thread_id=None):
    config = load_config(data_dir)
    if config is None:
        return False
    # Outbound routing is separate from the bot identity used to receive commands.
    webhook_path = Path(data_dir) / "seatalk-notifications.json"
    if webhook_path.exists():
        try:
            destination = json.loads(webhook_path.read_text(encoding="utf-8"))
            url = destination["webhook_url"]
        except (OSError, ValueError, KeyError, TypeError):
            raise SeaTalkError("Cấu hình webhook thông báo không hợp lệ.") from None
        send_webhook(url, notification_text(subject, text))
        return True
    group_mode = config.get("mode", "single") == "group"
    if group_mode and group_id is not None and group_id != config["group_id"]:
        raise SeaTalkError("Nhóm phản hồi không khớp cấu hình SeaTalk.")
    if not group_mode and (group_id is not None or thread_id is not None):
        raise SeaTalkError("Không thể gửi phản hồi thread bằng cấu hình nhắn riêng.")
    client = Client(config["app_id"], read_secret(config["app_id"]))
    content = notification_text(subject, text)
    if group_mode:
        if thread_id is None:
            client.send_group_text(config["group_id"], content)
        else:
            client.send_group_text(config["group_id"], content, thread_id=thread_id)
    else:
        client.send_text(config["employee_code"], content)
    return True


def send_webhook(url, content, opener=None):
    if not isinstance(url, str) or not re.fullmatch(
        r"https://openapi\.seatalk\.io/webhook/group/[A-Za-z0-9_-]+", url
    ):
        raise SeaTalkError("Địa chỉ webhook SeaTalk không hợp lệ.")
    request = Request(
        url,
        data=json.dumps(Client._message(content), ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with (opener or build_opener(NoRedirect())).open(request, timeout=30) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise SeaTalkError("Phản hồi webhook vượt giới hạn.", True)
        result = json.loads(body)
    except HTTPError as error:
        code = error.code
        error.close()
        raise SeaTalkError(f"Webhook SeaTalk trả HTTP {code}; không tự gửi lại.", True) from None
    except (URLError, OSError, ValueError):
        raise SeaTalkError(
            "Không xác nhận được gửi webhook SeaTalk; không tự gửi lại để tránh trùng tin.", True
        ) from None
    if not isinstance(result, dict) or type(result.get("code")) is not int:
        raise SeaTalkError("Phản hồi webhook SeaTalk không hợp lệ.", True)
    if result["code"] != 0:
        raise SeaTalkError(f"Webhook SeaTalk từ chối thông báo, mã {result['code']}.")


def send_file(data_dir, filename, content, *, group_id=None, thread_id=None):
    config = load_config(data_dir)
    if config is None:
        return False
    if config.get("mode", "single") == "group":
        if group_id is not None and group_id != config["group_id"]:
            raise SeaTalkError("Nhóm nhận file không khớp cấu hình SeaTalk.")
    elif group_id is not None or thread_id is not None:
        raise SeaTalkError("Không thể gửi file vào thread nhóm bằng cấu hình nhắn riêng.")
    client = Client(config["app_id"], read_secret(config["app_id"]))
    client.send_file(config, filename, content, thread_id=thread_id)
    return True
