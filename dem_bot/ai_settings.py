"""Machine-local AI preferences, separate from credentials and business settings."""

import json
import os
from pathlib import Path
import re
import tempfile


def validate(values):
    if not isinstance(values, dict) or type(values.get("enabled")) is not bool:
        raise ValueError("Cấu hình AI không hợp lệ.")
    model = values.get("model", "")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,120}", model) or "cloud" in model.lower():
        raise ValueError("Chọn tên model local hợp lệ, không dùng model cloud.")
    return {"enabled": values["enabled"], "model": model}


def read(data_dir):
    path = Path(data_dir) / "ai-settings.json"
    if not path.exists():
        return {"enabled": os.environ.get("DEM_COMMAND_AI_ENABLED") == "1"
                and os.environ.get("DEM_COMMAND_AI_PROVIDER") == "ollama",
                "model": os.environ.get("DEM_COMMAND_AI_MODEL", "qwen3:4b")}
    try:
        if path.stat().st_size > 4096:
            raise ValueError()
        return validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        raise ValueError("Không đọc được cấu hình AI. Lệnh chuẩn vẫn dùng được.") from None


def save(data_dir, values):
    values = validate(values)
    directory = Path(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".ai-settings-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(values, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, directory / "ai-settings.json")
    finally:
        Path(name).unlink(missing_ok=True)
    return {"ok": True, "message": "Đã lưu AI local. Không cần khởi động lại DEM.", **values}
