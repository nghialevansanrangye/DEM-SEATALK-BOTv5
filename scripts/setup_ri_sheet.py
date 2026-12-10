"""Grant Google Sheets write access for the command-triggered RI workflow."""

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot.ri_sheet import WRITE_SCOPES  # noqa: E402 -- project path bootstrap above
from dem_bot.source_settings import (  # noqa: E402 -- project path bootstrap above
    sheet_id as configured_sheet_id,
)


def main():
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import AuthorizedSession

    directory = ROOT / "data"
    saved = json.loads((directory / "google-sheet-token.json").read_text(encoding="utf-8"))
    config = {
        "installed": {
            "client_id": saved["client_id"],
            "client_secret": saved["client_secret"],
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }
    flow = InstalledAppFlow.from_client_config(config, WRITE_SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    with AuthorizedSession(creds) as session:
        response = session.get(
            "https://sheets.googleapis.com/v4/spreadsheets/" + configured_sheet_id(directory),
            params={"fields": "spreadsheetId"},
            timeout=30,
        )
        response.raise_for_status()
    temporary = directory / "google-sheet-write-token.tmp"
    temporary.write_text(creds.to_json(), encoding="utf-8")
    temporary.replace(directory / "google-sheet-write-token.json")
    print("Đã lưu quyền Google cho luồng ghi RI. Không gửi dữ liệu hay tin nhắn thử.")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("Chưa cấp được quyền ghi Google Sheets. Quyền đọc cũ vẫn giữ nguyên.")
        sys.exit(1)
