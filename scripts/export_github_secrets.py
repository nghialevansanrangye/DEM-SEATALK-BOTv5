"""Export GitHub Secrets from local data directory for easy copy-paste."""

from pathlib import Path
import hashlib
import json

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"


def read_content(filename):
    path = DATA_DIR / filename
    if path.is_file():
        try:
            return path.read_text(encoding="utf-8").strip()
        except Exception:
            return ""
    return ""


def main():
    print("=" * 60)
    print(" DANH SÁCH GIÁ TRỊ CẦN CẤU HÌNH VÀO GITHUB SECRETS ")
    print("=" * 60)
    print("Vào GitHub Repo > Settings > Secrets and variables > Actions > New repository secret\n")

    gmail_filename = "gmail-token.json"
    try:
        config = json.loads(read_content("email-report.json"))
        sender = config["sender"]
        digest = hashlib.sha256(sender.casefold().encode("utf-8")).hexdigest()
        named = f"gmail-token-{digest}.json"
        if config.get("sender_policy") == "account" or (DATA_DIR / named).is_file():
            gmail_filename = named
    except (ValueError, KeyError, TypeError, AttributeError):
        pass

    secrets = [
        ("GOOGLE_SHEET_TOKEN", "google-sheet-token.json"),
        ("GMAIL_TOKEN", gmail_filename),
        ("EMAIL_REPORT_CONFIG", "email-report.json"),
    ]

    for secret_name, filename in secrets:
        val = read_content(filename)
        print("-" * 60)
        print(f"👉 Tên Secret: {secret_name}")
        if val:
            print("👉 Giá trị (copy đoạn dưới):")
            print(val)
        else:
            print(f"(Không tìm thấy file {filename} trong thư mục data/)")
        print()

    print("=" * 60)


if __name__ == "__main__":
    main()
