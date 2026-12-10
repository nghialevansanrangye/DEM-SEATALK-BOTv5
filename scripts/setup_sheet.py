"""Configure read-only Sheets access for command-triggered warehouse checks."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import shutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dem_bot.sheet_source import SCOPES, SheetSourceError, verify_sheet_access  # noqa: E402

MAX_BYTES = 20 * 1024 * 1024


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".setup-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def configure(directory, private_sheet, sites, reader=None, candidate_token=None):
    """Activate selected warehouses only after every source can be read."""
    if (
        not isinstance(sites, (list, tuple))
        or not 1 <= len(sites) <= 2
        or any(site not in ("VNDL", "VNDB") for site in sites)
        or len(set(sites)) != len(sites)
    ):
        raise ValueError("Chọn VNDL, VNDB hoặc cả hai; không lặp kho.")
    config = {
        "enabled": True,
        "private_sheet": bool(private_sheet),
        "sites": list(sites),
    }
    directory = Path(directory)
    if reader is None:
        reader = verify_sheet_access

    def verify(candidate_dir, site):
        try:
            reader(config, candidate_dir, MAX_BYTES, site)
        except SheetSourceError as error:
            error.setup_site = site
            raise

    if candidate_token is None:
        for site in sites:
            verify(directory, site)
    else:
        # Validate a new Google account without replacing existing credentials
        # when consent succeeded but it cannot read the selected workbook.
        with tempfile.TemporaryDirectory(prefix="dem-sheet-setup-") as temporary:
            candidate_dir = Path(temporary)
            source_path = directory / "source-settings.json"
            if source_path.is_file():
                shutil.copy2(source_path, candidate_dir / "source-settings.json")
            candidate_path = candidate_dir / "google-sheet-token.json"
            atomic_json(candidate_path, candidate_token)
            for site in sites:
                verify(candidate_dir, site)
            verified_token = json.loads(candidate_path.read_text(encoding="utf-8"))
        atomic_json(directory / "google-sheet-token.json", verified_token)
    atomic_json(directory / "bot.json", config)
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", action="append", choices=("VNDL", "VNDB"))
    args = parser.parse_args()
    directory = ROOT / "data"
    directory.mkdir(parents=True, exist_ok=True)
    print("Cấu hình Google Sheets chỉ đọc; không gửi tin thử ở bước này.")
    print("Dùng lệnh check gap để kiểm tra hai kho bằng một phiên đăng nhập WMS dùng chung.")
    sites = args.site
    if not sites:
        raw = input("Kho đối chiếu [VNDB,VNDL]: ")
        sites = [value.strip().upper() for value in (raw or "VNDB,VNDL").split(",")]
    if (
        not 1 <= len(sites) <= 2
        or any(site not in ("VNDL", "VNDB") for site in sites)
        or len(set(sites)) != len(sites)
    ):
        print("Kho không hợp lệ hoặc bị lặp. Chưa đổi cấu hình.")
        return 1
    private = input("Sheet riêng tư? [Y/n]: ").strip().lower() != "n"
    token = directory / "google-sheet-token.json"
    reuse = (
        private
        and token.is_file()
        and input("Dùng lại quyền đọc Sheet đã lưu? [Y/n]: ").strip().lower() != "n"
    )
    candidate_token = None
    try:
        if private and not reuse:
            from google_auth_oauthlib.flow import InstalledAppFlow

            path = Path(
                input("Đường dẫn tới FILE JSON OAuth Desktop app: ").strip().strip('"')
            ).expanduser()
            if not path.is_file() or path.suffix.lower() != ".json":
                print("Cần chọn đúng file .json đã tải từ Google Cloud.")
                return 1
            flow = InstalledAppFlow.from_client_secrets_file(str(path), SCOPES)
            credentials = flow.run_local_server(port=0, access_type="offline", prompt="consent")
            candidate_token = json.loads(credentials.to_json())
        configure(directory, private, sites, candidate_token=candidate_token)
    except Exception:
        print("Chưa đọc được đầy đủ các tab của kho đã chọn. Kiểm tra quyền Sheet và mạng.")
        print("Cấu hình bot trước đó vẫn giữ nguyên; không gửi tin ở bước này.")
        return 1
    print("Đã lưu cấu hình. Mở bot và đăng nhập WMS; dùng lệnh check gap khi cần đối chiếu.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
