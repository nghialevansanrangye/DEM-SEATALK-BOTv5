"""Exercise only local AI with synthetic chat; never execute DEM business work."""
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dem_bot import ai_settings, local_ai  # noqa: E402
from dem_bot.commands import default_registry  # noqa: E402
from dem_bot.conversation import Conversation  # noqa: E402

with tempfile.TemporaryDirectory() as directory:
    ai_settings.save(directory, {"enabled": True, "model": sys.argv[1] if len(sys.argv) > 1 else "qwen3:4b"})
    def complete(*args):
        try:
            answer = local_ai.complete(*args)
            print("MODEL " + json.dumps(answer, ensure_ascii=True), flush=True)
            return answer
        except Exception as error:
            print("MODEL ERROR " + type(error).__name__ + ": " + str(error), flush=True)
            raise
    chat = Conversation(directory, complete=complete)
    results = []
    for phrase in ("Xin chào, bạn giúp được gì?", "Mình muốn lấy dữ liệu để cập nhật bảng tính",
                   "Kho L ngày 12/12/2026 nhé", "Kho B cũng vậy", "đúng"):
        started = time.monotonic()
        result = chat.route("smoke", phrase, default_registry())
        results.append(result)
        print(json.dumps({"input": phrase, "seconds": round(time.monotonic() - started, 2),
                          "result": result}, ensure_ascii=True), flush=True)
    passed = (all(isinstance(r, dict) and r.get("ok") for r in results[:4])
              and results[2].get("proposed_command") == "sheet VNDL 12/12/2026"
              and results[3].get("proposed_command") == "sheet VNDB 12/12/2026"
              and results[4] == "sheet VNDB 12/12/2026")
    print("PASS" if passed else "FAIL", flush=True)
    sys.exit(0 if passed else 1)
