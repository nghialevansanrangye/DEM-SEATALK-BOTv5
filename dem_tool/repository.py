"""Durable workspace drafts, images and Cell List snapshots.

Each desktop runtime owns one repository; database paths and locks never live
in HTTP module globals. Existing SQLite tables and revision checks are retained.
"""

from contextlib import closing
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import uuid

from .config import SITES as SITE_SET
from .database import initialize_database


def product_image_key(site, sku):
    if site not in SITE_SET or not isinstance(sku, str) or not sku.strip() or len(sku) > 160:
        raise ValueError("Chọn đúng kho và SKU trước khi tải ảnh.")
    return site, sku.strip()


class WorkspaceRepository:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.database = self.data_dir / "dem.sqlite3"
        self.lock = threading.Lock()

    def initialize(self):
        initialize_database(self.data_dir, self.database)

    def save_product_image(self, site, sku, content):
        site, sku = product_image_key(site, sku)
        if len(content) > 2 * 1024 * 1024:
            raise ValueError("Ảnh sau thu nhỏ phải dưới 2 MB.")
        if content.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif content.startswith(b"\xff\xd8\xff") and content.endswith(b"\xff\xd9"):
            mime = "image/jpeg"
        elif content[:4] == b"RIFF" and content[8:12] == b"WEBP":
            mime = "image/webp"
        else:
            raise ValueError("Chỉ nhận ảnh JPG, PNG hoặc WebP; không nhận SVG hay HTML.")
        revision = str(uuid.uuid4())
        with self.lock, closing(sqlite3.connect(self.database)) as cx, cx:
            cx.execute(
                "INSERT INTO product_images(site,sku,mime,content,revision) VALUES(?,?,?,?,?) ON CONFLICT(site,sku) DO UPDATE SET mime=excluded.mime,content=excluded.content,revision=excluded.revision",
                (site, sku, mime, content, revision),
            )
        return {"site": site, "sku": sku, "revision": revision}

    # Compatibility adapters keep the existing server API and configurable row limit.

    def cell_list_summary(self, site):
        if site not in SITE_SET:
            raise ValueError("Kho không hợp lệ.")
        fields = "id,period,created,digest,row_count,col_count,source_tab,is_active,activated"
        with closing(sqlite3.connect(self.database)) as cx, cx:
            fetched = cx.execute(
                "SELECT "
                + fields
                + " FROM cell_list_versions WHERE site=? ORDER BY created DESC LIMIT 24",
                (site,),
            ).fetchall()
        names = fields.split(",")
        versions = [dict(zip(names, row)) for row in fetched]
        for item in versions:
            item["is_active"] = bool(item["is_active"])
            item["digest"] = item["digest"][:12]
        active = next((r for r in versions if r["is_active"]), None)
        return {
            "site": site,
            "active": active,
            "versions": versions,
            "upload_requires_admin": False,
        }

    def cell_list_rows(self, site, version_id):
        """Return a pinned Cell List grid; never substitute another site's grid."""
        if site not in SITE_SET:
            raise ValueError("Kho không hợp lệ.")
        if not version_id or not re.fullmatch(r"[0-9a-f-]{36}", version_id):
            raise ValueError("Phiên bản Cell List không hợp lệ.")
        with closing(sqlite3.connect(self.database)) as cx, cx:
            record = cx.execute(
                "SELECT rows_json,period,digest FROM cell_list_versions WHERE site=? AND id=?",
                (site, version_id),
            ).fetchone()
        if not record:
            raise ValueError("Không tìm thấy phiên bản Cell List của kho này.")
        return {
            "site": site,
            "version_id": version_id,
            "period": record[1],
            "digest": record[2][:12],
            "rows": json.loads(record[0]),
        }

    def load_draft(self, site, owner="__shared__"):
        if site not in SITE_SET:
            raise ValueError("Kho không hợp lệ.")
        with closing(sqlite3.connect(self.database)) as cx, cx:
            record = cx.execute(
                "SELECT rows_json,cell_list_version_id,updated,revision FROM user_drafts WHERE site=? AND owner=?",
                (site, owner),
            ).fetchone()
        if not record:
            return {"site": site, "rows": [], "cell_list_version_id": None, "updated": None}
        return {
            "site": site,
            "rows": json.loads(record[0]),
            "cell_list_version_id": record[1],
            "updated": record[2],
            "draft_revision": record[3],
        }

    def save_draft(self, payload, owner="__shared__"):
        site = payload.get("site", "")
        if site not in SITE_SET:
            raise ValueError("Kho không hợp lệ.")
        raw_rows = payload.get("rows", [])
        if not isinstance(raw_rows, list) or len(raw_rows) > 20000:
            raise ValueError("Nháp quá 20.000 dòng hoặc sai định dạng.")
        clean = []
        for item in raw_rows:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("values"), list)
                or len(item["values"]) != 43
            ):
                raise ValueError("Dòng nháp phải đủ đúng 43 cột.")
            clean.append(
                {
                    "raw": str(item.get("raw", ""))[:400],
                    "values": [str(v if v is not None else "") for v in item["values"]],
                    "matched": bool(item.get("matched", False)),
                    "manualLocationId": bool(item.get("manualLocationId", False)),
                }
            )
        version_id = payload.get("cell_list_version_id")
        if version_id:
            with closing(sqlite3.connect(self.database)) as cx, cx:
                if not cx.execute(
                    "SELECT 1 FROM cell_list_versions WHERE site=? AND id=?", (site, version_id)
                ).fetchone():
                    raise ValueError("Cell List không thuộc kho này.")
        else:
            version_id = None
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        revision = str(uuid.uuid4())
        with self.lock, closing(sqlite3.connect(self.database)) as cx, cx:
            cx.execute("BEGIN IMMEDIATE")
            previous = cx.execute(
                "SELECT revision FROM user_drafts WHERE owner=? AND site=?", (owner, site)
            ).fetchone()
            current_revision = previous[0] if previous else None
            if owner != "__shared__" and payload.get("draft_revision") != current_revision:
                raise ValueError(
                    "Nháp đã thay đổi ở cửa sổ khác của tài khoản này. Sao chép dữ liệu đang nhập trước khi tải lại trang."
                )
            cx.execute(
                """INSERT INTO user_drafts(owner,site,updated,rows_json,cell_list_version_id,revision)
              VALUES(?,?,?,?,?,?) ON CONFLICT(owner,site) DO UPDATE SET updated=excluded.updated,
              rows_json=excluded.rows_json,cell_list_version_id=excluded.cell_list_version_id,revision=excluded.revision""",
                (owner, site, now, json.dumps(clean, ensure_ascii=False), version_id, revision),
            )
        return {"site": site, "row_count": len(clean), "updated": now, "draft_revision": revision}

    def save_cell_list_draft(self, site, period, source_id, tab, rows, width):
        if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", period):
            raise ValueError("Kỳ Cell List phải có dạng YYYY-MM.")
        canonical = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        with self.lock, closing(sqlite3.connect(self.database)) as cx, cx:
            old = cx.execute(
                "SELECT id FROM cell_list_versions WHERE site=? AND period=? AND digest=?",
                (site, period, digest),
            ).fetchone()
            if old:
                version_id = old[0]
            else:
                version_id = str(uuid.uuid4())
                cx.execute(
                    """INSERT INTO cell_list_versions
                  (id,site,period,created,digest,source_id,source_tab,row_count,col_count,rows_json)
                  VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (
                        version_id,
                        site,
                        period,
                        now,
                        digest,
                        source_id,
                        tab,
                        len(rows),
                        width,
                        canonical,
                    ),
                )
        return version_id, bool(old)

    def activate_cell_list(self, site, version_id):
        with self.lock, closing(sqlite3.connect(self.database)) as cx, cx:
            row = cx.execute(
                "SELECT site FROM cell_list_versions WHERE id=?", (version_id,)
            ).fetchone()
            if row is None or row[0] != site:
                raise ValueError("Phiên bản Cell List không tồn tại trong kho được chọn.")
            cx.execute("UPDATE cell_list_versions SET is_active=0 WHERE site=?", (site,))
            cx.execute(
                "UPDATE cell_list_versions SET is_active=1,activated=? WHERE id=?",
                (dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), version_id),
            )
