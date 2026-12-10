"""Automated email report runner for GitHub Actions or scheduled tasks.

Reads Google Sheets, fills the warehouse handoff Excel template, sends
the email via Gmail, and optionally sends a notification to SeaTalk.
"""

import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dem_bot import mail_report, seatalk  # noqa: E402


def setup_data_dir(data_dir):
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    # 1. Google Sheets token
    sheet_secret = os.environ.get("GOOGLE_SHEET_TOKEN")
    if sheet_secret:
        (data_dir / "google-sheet-token.json").write_text(sheet_secret.strip(), encoding="utf-8")

    # 2. Gmail token
    gmail_secret = os.environ.get("GMAIL_TOKEN")
    if gmail_secret:
        (data_dir / "gmail-token.json").write_text(gmail_secret.strip(), encoding="utf-8")

    # 3. Email report config
    report_config_secret = os.environ.get("EMAIL_REPORT_CONFIG")
    if report_config_secret:
        (data_dir / "email-report.json").write_text(report_config_secret.strip(), encoding="utf-8")

    # 4. SeaTalk notifications
    seatalk_notif_secret = os.environ.get("SEATALK_NOTIFICATIONS")
    if seatalk_notif_secret:
        (data_dir / "seatalk-notifications.json").write_text(
            seatalk_notif_secret.strip(), encoding="utf-8"
        )

    seatalk_config_secret = os.environ.get("SEATALK_CONFIG")
    if seatalk_config_secret:
        (data_dir / "seatalk.json").write_text(seatalk_config_secret.strip(), encoding="utf-8")

    # Ensure template path is resolved correctly across environments
    config_path = data_dir / "email-report.json"
    if config_path.exists():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            template_path = Path(config.get("template_path", ""))
            if not template_path.is_file():
                candidates = list((ROOT / "templates").glob("*.xlsx")) + list(
                    data_dir.glob("*.xlsx")
                )
                if candidates:
                    config["template_path"] = str(candidates[0].resolve())
                    config_path.write_text(
                        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    print(f"Sử dụng file mẫu Excel: {config['template_path']}")

            # An explicitly supplied secret belongs only to the configured
            # sender. Never clone one mailbox's token into other accounts.
            if gmail_secret and mail_report._email(config.get("sender")):
                from dem_bot.mail_accounts import account_file

                account_file(data_dir, config["sender"]).write_text(
                    gmail_secret.strip(), encoding="utf-8"
                )
        except Exception as err:
            print(f"Lưu ý khi chuẩn bị cấu hình: {err}")


def main():
    data_dir = ROOT / "data"
    setup_data_dir(data_dir)

    db = data_dir / "bot.sqlite3"
    owner = "cron-report"

    print("==================================================")
    print(" BẮT ĐẦU QUY TRÌNH TẠO PHIẾU VÀ GỬI EMAIL BÁO CÁO ")
    print("==================================================")

    # 1. Đọc Google Sheets và điền file Excel
    print("\n1. Đang đọc dữ liệu Google Sheets và tạo phiếu Excel...")
    prep_result = mail_report.prepare(db, data_dir, owner)
    print(f"   -> Kết quả: {prep_result.get('message')}")

    # 2. Gửi email qua Gmail API
    print("\n2. Đang gửi email đính kèm phiếu Excel qua Gmail...")
    send_result = mail_report.confirm(db, data_dir, owner)
    print(f"   -> Kết quả: {send_result.get('message')}")

    # 3. Bắn thông báo kết quả vào SeaTalk
    try:
        msg = send_result.get("message") or "Đã gửi email báo cáo thành công."
        notified = seatalk.send_notification(data_dir, "DEM Bot Báo Cáo Mail", msg)
        if notified:
            print("\n3. Đã gửi thông báo kết quả vào nhóm SeaTalk.")
        else:
            print("\n3. Bỏ qua thông báo SeaTalk (chưa cấu hình webhook hoặc tắt thông báo).")
    except Exception as err:
        print(f"\n3. Không thể gửi thông báo SeaTalk: {err}")

    print("\n==================================================")
    print(" QUY TRÌNH HOÀN TẤT THÀNH CÔNG! ")
    print("==================================================")


if __name__ == "__main__":
    try:
        main()
    except mail_report.MailReportError as error:
        print(f"\n[LỖI NGHIỆP VỤ]: {error}", file=sys.stderr)
        sys.exit(1)
    except Exception as error:
        print(f"\n[LỖI HỆ THỐNG]: {error}", file=sys.stderr)
        sys.exit(1)
