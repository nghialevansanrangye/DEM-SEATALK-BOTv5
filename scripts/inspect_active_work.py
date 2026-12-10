"""Read local task counts before an application update, without changing state."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3

root = Path(__file__).resolve().parents[1]
with closing(sqlite3.connect((root / "data/bot.sqlite3").as_uri() + "?mode=ro", uri=True)) as cx:
    drafts = [json.loads(row[0]) for row in cx.execute("SELECT data FROM ri_qc_drafts")]
    print(
        json.dumps(
            {
                "qc_orders": sum(len(d.get("orders", {})) for d in drafts),
                "qc_running": sum(d.get("state") == "running" for d in drafts),
                "gap_active": cx.execute(
                    "SELECT count(*) FROM reconcile_jobs WHERE state IN ('running','pending')"
                ).fetchone()[0],
                "commands_active": cx.execute(
                    "SELECT count(*) FROM seatalk_command_jobs WHERE state IN ('running','pending')"
                ).fetchone()[0],
            }
        )
    )
