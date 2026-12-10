"""Import only reusable local SeaTalk/Sheets configuration, never inventory."""

import argparse
import json
import os
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = ("seatalk.json", "google-sheet-token.json")
MAX_CONFIG_BYTES = 512 * 1024


def migrate(source, destination):
    source, destination = Path(source), Path(destination)
    if not source.is_dir():
        raise ValueError("Cần chọn thư mục data của DEM cũ.")
    destination.mkdir(parents=True, exist_ok=True)
    copied, skipped = [], []
    for name in ALLOWLIST:
        old, new = source / name, destination / name
        if new.exists() or new.is_symlink() or not old.exists():
            skipped.append(name)
            continue
        if old.is_symlink() or not old.is_file() or old.stat().st_size > MAX_CONFIG_BYTES:
            raise ValueError("File cấu hình nguồn không hợp lệ.")
        body = old.read_bytes()
        if len(body) > MAX_CONFIG_BYTES or not isinstance(json.loads(body), dict):
            raise ValueError("File cấu hình nguồn không hợp lệ.")
        fd, temporary = tempfile.mkstemp(prefix=".import-", dir=destination)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            # Exclusive atomic publication: even a concurrent import cannot
            # overwrite a configuration already present at the destination.
            try:
                os.link(temporary, new)
            except FileExistsError:
                skipped.append(name)
            else:
                copied.append(name)
        finally:
            Path(temporary).unlink(missing_ok=True)
    return copied, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="Thư mục data của bản DEM cũ")
    args = parser.parse_args()
    try:
        copied, skipped = migrate(args.source, ROOT / "data")
    except Exception:
        print("Không nhập được cấu hình. Kiểm tra thư mục data và quyền truy cập file.")
        return 1
    print("Đã nhập: " + (", ".join(copied) or "không có file mới"))
    print("Bỏ qua: " + (", ".join(skipped) or "không có"))
    print(
        "Chạy CAU_HINH_SHEET.bat để bật lịch mới. Khóa SeaTalk dùng lại trên cùng máy/tài khoản Windows."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
