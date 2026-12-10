"""Consistent local SQLite backups without stopping the desktop app."""

from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3


def main():
    root = Path(__file__).resolve().parents[1]
    destination = root / "backups" / ("qc-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    destination.mkdir(parents=True, exist_ok=False)
    sources = [
        ("workspace", root / "data" / "bot.sqlite3"),
        ("installed", Path(os.environ["LOCALAPPDATA"]) / "DEM Workspace" / "data" / "bot.sqlite3"),
    ]
    for label, source in sources:
        if not source.is_file():
            continue
        target = destination / (label + ".sqlite3")
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=10)) as src:
            with closing(sqlite3.connect(target)) as dst:
                src.backup(dst, pages=256, sleep=0.05)
                if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("Backup validation failed: " + label)
                tables = {
                    r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                drafts = (
                    [json.loads(r[0]) for r in dst.execute("SELECT data FROM ri_qc_drafts")]
                    if "ri_qc_drafts" in tables
                    else []
                )
                orders = [o for d in drafts for o in d.get("orders", {}).values()]
                print(
                    json.dumps(
                        dict(
                            source=label,
                            backup=str(target),
                            drafts=len(drafts),
                            orders=len(orders),
                            unfinished=sum(not o.get("done") for o in orders),
                            receipts=(
                                dst.execute("SELECT count(*) FROM ri_qc_receipts").fetchone()[0]
                                if "ri_qc_receipts" in tables
                                else 0
                            ),
                        )
                    )
                )


if __name__ == "__main__":
    main()
