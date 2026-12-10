"""Import an SPX Bash cURL command into Windows Credential Manager."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot.spx_session import SpxError, parse_curl, save_config

ROOT = Path(__file__).resolve().parents[1]


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else ""
    if not path:
        import tkinter as tk
        from tkinter import simpledialog

        window = tk.Tk()
        window.withdraw()
        try:
            path = (
                simpledialog.askstring(
                    "Cấu hình SPX",
                    "Dán đường dẫn file chứa cURL Bash của request spx.shopee.vn:",
                    parent=window,
                )
                or ""
            )
        finally:
            window.destroy()
    if not path.strip():
        return 0
    source = Path(path.strip().strip('"'))
    if not source.is_file() or source.stat().st_size > 128 * 1024:
        raise SpxError("File cURL SPX không hợp lệ hoặc quá lớn.")
    save_config(ROOT, parse_curl(source.read_text(encoding="utf-8-sig")))
    print("Đã lưu phiên SPX vào Windows Credential Manager.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SpxError as error:
        print(str(error))
        raise SystemExit(1)
