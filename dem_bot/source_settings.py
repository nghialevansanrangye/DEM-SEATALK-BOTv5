"""Private workbook destinations; never bundled with the application."""

import json
from pathlib import Path
import re
import os
import tempfile

# Shared team destinations only; never include credentials in these defaults.
TEAM_SHEETS = {
    "inventory_sheet_id": "1v9xCvbWPcQnvfxvNX1ztYptfZisxRFi6vSTMHLZM1Rk",
    "handover_sheet_id": "17mGAO7-SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss",
}


def read(data_dir):
    try:
        path = Path(data_dir) / "source-settings.json"
        if not path.exists():
            return {}
        if path.stat().st_size > 16384:
            raise ValueError()
        result = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (OSError, ValueError):
        raise ValueError("Không đọc được cấu hình nguồn Sheet trên máy này.") from None


def sheet_id(data_dir, purpose="inventory"):
    value = read(data_dir).get(purpose + "_sheet_id", TEAM_SHEETS.get(purpose + "_sheet_id", ""))
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", value):
        raise ValueError(
            "Chưa cấu hình nguồn Sheet " + ("đối soát SPX." if purpose == "handover" else "kho.")
        )
    return value


def save(data_dir, values):
    normalized = {}
    for purpose in ("inventory", "handover"):
        value = str(values.get(purpose + "_sheet_id", "")).strip()
        match = re.fullmatch(
            r"https://docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]{20,128})(?:/[^\s]*)?", value
        )
        if match:
            value = match.group(1)
        if value and not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", value):
            raise ValueError("Mã hoặc link Google Sheet không hợp lệ.")
        if value:
            normalized[purpose + "_sheet_id"] = value
    if not normalized:
        raise ValueError("Nhập ít nhất một link hoặc mã Google Sheet.")
    directory = Path(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    current = read(directory)
    current.update(normalized)
    fd, name = tempfile.mkstemp(prefix=".source-settings-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(current, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, directory / "source-settings.json")
    finally:
        Path(name).unlink(missing_ok=True)
    return {"ok": True, "message": "Đã lưu nguồn Sheet. Cần cấp quyền Google để đọc hoặc cập nhật."}
