"""Configure command reception using the WebSocket URL from the SeaTalk portal."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot import seatalk  # noqa: E402


def default_websocket_url():
    from dem_bot.seatalk_receiver import DEFAULT_WEBSOCKET_URL

    return DEFAULT_WEBSOCKET_URL


def validate_url(value):
    from dem_bot.seatalk_receiver import validate_websocket_url

    return validate_websocket_url(value)


def configure(directory, url, validator=validate_url):
    """Validate locally before replacing config; no connection or test message."""
    directory = Path(directory)
    endpoint = validator(url)
    if seatalk.load_config(directory) is None:
        raise ValueError("Cấu hình nơi nhận SeaTalk trước khi bật nhận lệnh.")
    config = {"enabled": True, "transport": "websocket", "url": endpoint}
    directory.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".seatalk-incoming-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(config, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / "seatalk-incoming.json")
    finally:
        Path(temporary).unlink(missing_ok=True)
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url",
        help="Override the provided SeaTalk SDK WebSocket URL when your portal uses another endpoint",
    )
    args = parser.parse_args()
    print("Nhận lệnh check gap trên SeaTalk; không tạo lịch kiểm tra theo giờ.")
    print("Trong SeaTalk Developer Center, mở ứng dụng bot > Gọi lại sự kiện > WebSocket.")
    print("Có thể nhấn Enter để dùng URL mặc định từ SeaTalk SDK 0.0.3 đã cung cấp.")
    print("Chỉ thay URL nếu SeaTalk Developer Center của bạn chỉ định môi trường khác.")
    print(
        "Không nhập App Secret hoặc token vào URL. Khóa bot dùng lại từ Windows Credential Manager."
    )
    url = args.url
    if url is None:
        default_url = default_websocket_url()
        url = input("URL WebSocket [" + default_url + "]: ").strip() or default_url
    try:
        configure(ROOT / "data", url)
    except Exception:
        print("Chưa lưu cấu hình. Kiểm tra URL WebSocket và cấu hình nơi nhận SeaTalk.")
        print("Cấu hình cũ vẫn được giữ. Không gửi tin hoặc kiểm tra WMS ở bước này.")
        return 1
    print("Đã lưu cấu hình. Mở lại MO_BOT.bat và xem trạng thái nhận lệnh SeaTalk.")
    print(
        "Chỉ khi trạng thái đã kết nối, hoàn tất xác minh sự kiện trong SeaTalk nếu được yêu cầu."
    )
    print("Đăng nhập WMS trong app, rồi nhắn @bot check gap trong nhóm đã cấu hình.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
