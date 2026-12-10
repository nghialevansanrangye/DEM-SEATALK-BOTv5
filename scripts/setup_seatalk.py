"""Configure one SeaTalk destination and send one explicit test before enabling it."""

import argparse
import getpass
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot import seatalk  # noqa: E402


def read_previous(directory):
    path = directory / "seatalk.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (ValueError, OSError):
        return {}


def configure(directory, mode, app_id, secret, recipient, test, vault):
    """The previous destination stays active until the explicit test succeeds."""
    client = seatalk.Client(app_id, secret)
    config = {"enabled": bool(test), "mode": mode, "app_id": app_id}
    if mode == "group":
        config["group_id"] = recipient
        if test:
            client.send_group_text(
                recipient,
                "DEM SeaTalk Bot: tin nhắn thử vào nhóm này. Đang kiểm tra kết nối bot SeaTalk trước khi gửi báo cáo đối chiếu.",
            )
    elif mode == "single":
        code = client.lookup_employee(recipient)
        config.update({"employee_code": code, "recipient_email": recipient})
        if test:
            client.send_text(
                code,
                "DEM SeaTalk Bot: tin nhắn thử đến "
                + recipient
                + ". Đang kiểm tra kết nối nhắn riêng SeaTalk.",
            )
    else:
        raise seatalk.SeaTalkError("Chế độ nhận SeaTalk không hợp lệ.")
    if test:
        print("API SeaTalk đã chấp nhận tin thử. Kiểm tra cuộc trò chuyện đã chọn.")
    vault.set_password(seatalk.SERVICE, app_id, secret)
    directory = Path(directory)
    directory.mkdir(exist_ok=True)
    path = directory / "seatalk.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--test",
        action="store_true",
        help="Send exactly one test before enabling reports",
    )
    parser.add_argument("--mode", choices=("single", "group"), default="single")
    parser.add_argument("--group-id", help="Default opaque SeaTalk Group ID; never decoded")
    args = parser.parse_args()
    if os.name != "nt":
        raise SystemExit("Thiết lập này dùng Windows Credential Manager.")
    from keyring.backends.Windows import WinVaultKeyring

    directory = ROOT / "data"
    previous = read_previous(directory)
    print("Cấu hình SeaTalk: " + ("gửi vào một nhóm" if args.mode == "group" else "nhắn riêng"))
    default_app = previous.get("app_id", "")
    if not isinstance(default_app, str):
        default_app = ""
    app_id = (
        input("App ID" + (" [" + default_app + "]" if default_app else "") + ": ").strip()
        or default_app
    )
    secret = getpass.getpass("App Secret (Enter để dùng khóa đã lưu; không hiện ký tự): ").strip()
    try:
        if not secret:
            secret = seatalk.read_secret(app_id)
        if args.mode == "group":
            default_group = args.group_id or previous.get("group_id", "")
            recipient = (
                input(
                    "Group ID" + (" [" + default_group + "]" if default_group else "") + ": "
                ).strip()
                or default_group
            )
            print("Nơi nhận thử là nhóm: " + recipient)
        else:
            recipient = (
                input("Email SeaTalk người nhận [levan.nghia01@shopee.com]: ").strip()
                or "levan.nghia01@shopee.com"
            )
            print("Nơi nhận thử là tài khoản: " + recipient)
        if args.test:
            print("Sẽ gửi đúng một tin thử. Không tự thử lại khi có lỗi.")
        configure(directory, args.mode, app_id, secret, recipient, args.test, WinVaultKeyring())
        if args.test:
            print("Đã bật gửi SeaTalk đến nơi nhận trên. Cấu hình nhận lệnh để dùng check gap.")
        else:
            print("Đã lưu cấu hình nhưng chưa bật gửi tự động. Chạy lại với --test để thử trước.")
    except seatalk.SeaTalkError as error:
        print(str(error))
        print(
            "Chưa thay cấu hình gửi hiện có. Nếu đã thử gửi, kiểm tra SeaTalk trước khi chạy lại."
        )
        return 1
    except Exception:
        print(
            "Không lưu được cấu hình. Nếu API đã chấp nhận tin thử, kiểm tra SeaTalk trước khi thử lại."
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
