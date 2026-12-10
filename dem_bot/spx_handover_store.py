"""Account-scoped SPX source catalog. Stores parsed evidence, never raw attachments."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import time


class SourceCatalog:
    def __init__(self, data_dir, account):
        self.account = account.casefold()
        self.path = Path(data_dir) / "handover" / "source-catalog.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as cx, cx:
            cx.executescript("""
                CREATE TABLE IF NOT EXISTS source_files (
                    account TEXT NOT NULL, message_id TEXT NOT NULL,
                    part_key TEXT NOT NULL, revision TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(account, message_id, part_key));
                CREATE TABLE IF NOT EXISTS source_syncs (
                    account TEXT NOT NULL, day TEXT NOT NULL, evidence TEXT NOT NULL,
                    synced_at REAL NOT NULL, PRIMARY KEY(account,day));
                CREATE TABLE IF NOT EXISTS source_history (
                    account TEXT NOT NULL, day TEXT NOT NULL, digest TEXT NOT NULL,
                    evidence TEXT NOT NULL, first_seen REAL NOT NULL,
                    PRIMARY KEY(account,day,digest));
            """)

    def cached(self, message_id, part_key, revision):
        with closing(sqlite3.connect(self.path)) as cx:
            row = cx.execute(
                "SELECT payload FROM source_files WHERE account=? AND message_id=? AND part_key=? AND revision=?",
                (self.account, message_id, part_key, revision),
            ).fetchone()
        if row is None:
            return None
        try:
            value = json.loads(row[0])
        except (ValueError, TypeError):
            return None
        return value if isinstance(value, dict) else None

    def commit_sync(self, day, files, sources):
        # Snapshots refer only to the current successful Gmail search. Old cache
        # entries are never enumerated as candidates after deletion or a failed sync.
        evidence = json.dumps(sources, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(evidence.encode()).hexdigest()
        stamp = time.time()
        with closing(sqlite3.connect(self.path)) as cx, cx:
            for message_id, part_key, revision, payload in files:
                cx.execute(
                    "INSERT OR REPLACE INTO source_files VALUES (?,?,?,?,?)",
                    (self.account, message_id, part_key, revision, json.dumps(payload)),
                )
            cx.execute(
                "INSERT OR REPLACE INTO source_syncs VALUES (?,?,?,?)",
                (self.account, day.isoformat(), evidence, stamp),
            )
            cx.execute(
                "INSERT OR IGNORE INTO source_history VALUES (?,?,?,?,?)",
                (self.account, day.isoformat(), digest, evidence, stamp),
            )
