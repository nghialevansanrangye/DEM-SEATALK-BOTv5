"""Idempotent SQLite schema initialization; no data deletion or migration on import."""

import sqlite3
from contextlib import closing


def initialize_database(data_dir, database):
    data_dir.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(database)) as cx, cx:
        cx.execute(
            "CREATE TABLE IF NOT EXISTS sku_detail_cache(site TEXT NOT NULL, sku TEXT NOT NULL, payload TEXT NOT NULL, updated TEXT NOT NULL, PRIMARY KEY(site,sku))"
        )
        cx.execute(
            "CREATE TABLE IF NOT EXISTS product_images(site TEXT NOT NULL, sku TEXT NOT NULL, mime TEXT NOT NULL, content BLOB NOT NULL, revision TEXT NOT NULL, PRIMARY KEY(site,sku))"
        )
        cx.execute("""CREATE TABLE IF NOT EXISTS sessions(
          id TEXT PRIMARY KEY, site TEXT NOT NULL, title TEXT NOT NULL,
          created TEXT NOT NULL, rows_json TEXT NOT NULL, row_count INTEGER NOT NULL
        )""")
        cx.execute("CREATE INDEX IF NOT EXISTS session_site ON sessions(site, created DESC)")
        cx.execute("""CREATE TABLE IF NOT EXISTS cell_list_versions(
          id TEXT PRIMARY KEY, site TEXT NOT NULL, period TEXT NOT NULL,
          created TEXT NOT NULL, digest TEXT NOT NULL, source_id TEXT NOT NULL,
          source_tab TEXT NOT NULL, row_count INTEGER NOT NULL, col_count INTEGER NOT NULL,
          rows_json TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 0,
          activated TEXT, UNIQUE(site,period,digest)
        )""")
        cx.execute(
            "CREATE INDEX IF NOT EXISTS cell_list_site ON cell_list_versions(site,created DESC)"
        )
        if "cell_list_version_id" not in {x[1] for x in cx.execute("PRAGMA table_info(sessions)")}:
            cx.execute("ALTER TABLE sessions ADD COLUMN cell_list_version_id TEXT")
        if "save_key" not in {x[1] for x in cx.execute("PRAGMA table_info(sessions)")}:
            cx.execute("ALTER TABLE sessions ADD COLUMN save_key TEXT")
        cx.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS session_save_key ON sessions(site,save_key) WHERE save_key IS NOT NULL"
        )
        cx.execute("""CREATE TABLE IF NOT EXISTS working_drafts(
          site TEXT PRIMARY KEY, updated TEXT NOT NULL, rows_json TEXT NOT NULL,
          cell_list_version_id TEXT
        )""")

        cx.execute("""CREATE TABLE IF NOT EXISTS user_drafts(
          owner TEXT NOT NULL, site TEXT NOT NULL, updated TEXT NOT NULL,
          rows_json TEXT NOT NULL, cell_list_version_id TEXT, revision TEXT,
          PRIMARY KEY(owner,site))""")
        cx.execute(
            """INSERT OR IGNORE INTO user_drafts(owner,site,updated,rows_json,cell_list_version_id)
          SELECT '__shared__',site,updated,rows_json,cell_list_version_id FROM working_drafts"""
        )
        if "created_by" not in {x[1] for x in cx.execute("PRAGMA table_info(sessions)")}:
            cx.execute("ALTER TABLE sessions ADD COLUMN created_by TEXT")
