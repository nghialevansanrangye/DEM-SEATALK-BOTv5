"""Arriving persistence, isolated from QC drafts, baskets and inventory tables."""

from contextlib import contextmanager
from datetime import datetime, timezone
import sqlite3
import uuid


class ArrivingRepository:
    def __init__(self, path):
        self.path = str(path)
        with self.connection() as cx:
            cx.executescript("""
                CREATE TABLE IF NOT EXISTS arrivals (
                    id TEXT PRIMARY KEY, account TEXT NOT NULL, code TEXT NOT NULL,
                    requested_site TEXT NOT NULL, site TEXT NOT NULL DEFAULT '',
                    carrier TEXT NOT NULL, quality TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending', message TEXT NOT NULL DEFAULT '',
                    asn TEXT NOT NULL DEFAULT '', channel TEXT NOT NULL DEFAULT '',
                    created TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(account,code));
                CREATE TABLE IF NOT EXISTS arrival_receipts (
                    account TEXT, site TEXT, asn TEXT, row_id TEXT NOT NULL,
                    quality TEXT NOT NULL, state TEXT NOT NULL,
                    PRIMARY KEY(account,site,asn));
            """)
            # Process lock is held by DEM before this repository is created.
            # A POST may have succeeded before a crash: retain its receipt.
            cx.execute(
                "UPDATE arrivals SET state='uncertain', message=? WHERE state='submitting'",
                ("Mất phản hồi xác nhận; cần đối chiếu WMS trước khi gửi lại.",),
            )
            cx.execute("UPDATE arrivals SET state='pending' WHERE state='checking'")

    @contextmanager
    def connection(self):
        cx = sqlite3.connect(self.path, timeout=10)
        cx.row_factory = sqlite3.Row
        try:
            with cx:
                yield cx
        finally:
            cx.close()

    def rows(self, account):
        with self.connection() as cx:
            return [
                dict(r)
                for r in cx.execute(
                    "SELECT * FROM arrivals WHERE account=? AND archived=0 ORDER BY created,id",
                    (account,),
                )
            ]

    def add(self, account, codes, site, quality, carrier):
        added = 0
        with self.connection() as cx:
            cx.execute("BEGIN IMMEDIATE")
            count = cx.execute(
                "SELECT count(*) FROM arrivals WHERE account=? AND archived=0", (account,)
            ).fetchone()[0]
            for code in codes:
                old = cx.execute(
                    "SELECT id,archived FROM arrivals WHERE account=? AND code=?", (account, code)
                ).fetchone()
                if old is None or old[1]:
                    count += 1
                if count > 5000:
                    raise ValueError("Tối đa 5.000 đơn trong bảng; lưu trữ đơn hoàn tất trước.")
                if old:
                    cx.execute("UPDATE arrivals SET archived=0 WHERE id=?", (old[0],))
                    continue
                cx.execute(
                    """INSERT INTO arrivals
                    (id,account,code,requested_site,carrier,quality,created)
                    VALUES (?,?,?,?,?,?,?)""",
                    (
                        uuid.uuid4().hex,
                        account,
                        code,
                        site,
                        carrier,
                        quality,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
                added += 1
        return added

    def update(self, row_id, **values):
        allowed = {"site", "asn", "channel", "state", "message"}
        if not values or set(values) - allowed:
            raise ValueError("Trường cập nhật Arriving không hợp lệ.")
        with self.connection() as cx:
            cx.execute(
                "UPDATE arrivals SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
                (*values.values(), row_id),
            )

    def reserve(self, row):
        """Commit intent before POST, deduplicated by actual ASN, including aliases."""
        key = (row["account"], row["site"], row["asn"])
        with self.connection() as cx:
            cx.execute("BEGIN IMMEDIATE")
            old = cx.execute(
                "SELECT state FROM arrival_receipts WHERE account=? AND site=? AND asn=?", key
            ).fetchone()
            if old and old[0] != "rejected":
                return old[0]
            cx.execute(
                "INSERT OR REPLACE INTO arrival_receipts VALUES (?,?,?,?,?,?)",
                (*key, row["id"], row["quality"], "uncertain"),
            )
            cx.execute(
                "UPDATE arrivals SET state='submitting',message=? WHERE id=?",
                ("Đang xác nhận Arrive…", row["id"]),
            )
        return "reserved"

    def finish(self, row, receipt_state, state, message):
        with self.connection() as cx:
            cx.execute(
                "UPDATE arrival_receipts SET state=? WHERE account=? AND site=? AND asn=?",
                (receipt_state, row["account"], row["site"], row["asn"]),
            )
            cx.execute(
                "UPDATE arrivals SET state=?,message=? WHERE id=?", (state, message, row["id"])
            )

    def archive_done(self, account):
        with self.connection() as cx:
            cx.execute(
                "UPDATE arrivals SET archived=1 WHERE account=? AND state='done'", (account,)
            )

    def edit(self, account, row_id, quality):
        with self.connection() as cx:
            result = cx.execute(
                "UPDATE arrivals SET quality=? WHERE account=? AND id=? AND state IN ('pending','error')",
                (quality, account, row_id),
            )
            if result.rowcount != 1:
                raise ValueError("Chỉ sửa tình trạng kiện của đơn chưa gửi hoặc đã bị WMS từ chối.")

    def remove(self, account, row_id):
        with self.connection() as cx:
            result = cx.execute(
                "DELETE FROM arrivals WHERE account=? AND id=? AND state IN ('pending','error')",
                (account, row_id),
            )
            if result.rowcount != 1:
                raise ValueError(
                    "Chỉ xóa đơn chờ hoặc lỗi đã rõ kết quả; đơn chưa rõ kết quả phải đối chiếu."
                )
