"""Internal HTTP adapter for the DEM desktop UI and application services.

AppRuntime binds this handler to authenticated loopback requests. This module
has no standalone server entry point; desktop.py owns application lifetime.
"""

from contextlib import closing
from .repository import product_image_key
from .assets import PUBLIC_ASSETS
from .config import SITES as SITE_SET

from . import spreadsheet_io
from .spreadsheet_io import (
    col_index as col_index,
    xlsx_sheet_names as xlsx_sheet_names,
    read_cell_list_xlsx,
    sheet_xml as sheet_xml,
    create_xlsx,
)
from . import catalog
from .catalog import get_api_rows as get_api_rows, get_field as get_field
from . import monthly_ledger
from . import wms_sessions
from . import inventory_source
from . import sku_details
from . import wms
import datetime as dt
import io
import json
import mimetypes
import os
import re
import uuid
import sqlite3
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import xml.etree.ElementTree as ET
import zipfile
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler


def read_csv(content, max_rows):
    return spreadsheet_io.read_csv(content, max_rows=max_rows)


def read_xlsx(content, requested_sheet=None, *, max_rows):
    return spreadsheet_io.read_xlsx(content, requested_sheet, max_rows=max_rows)


def values_as_rows(payload):
    headers = payload.get("headers")
    rows = payload.get("rows")
    if not isinstance(headers, list) or len(headers) != 43:
        raise ValueError("Cần đúng 43 tiêu đề cột theo Autofil BF.")
    if not isinstance(rows, list) or len(rows) > 20000:
        raise ValueError("Dữ liệu xuất không hợp lệ hoặc quá 20.000 dòng.")
    result = []
    for row in rows:
        if not isinstance(row, list):
            raise ValueError("Định dạng dòng không hợp lệ.")
        result.append(
            [str(v if v is not None else "") for v in row[:43]] + [""] * max(0, 43 - len(row))
        )
    return [str(x) for x in headers], result


def normalize_catalog(payload, max_rows):
    return catalog.normalize_catalog(payload, max_rows=max_rows)


# Cell List được upload thủ công từ Excel, không sử dụng Google Sheets API.


class Handler(BaseHTTPRequestHandler):
    context = None
    server_version = "DEMWeb/0.1"

    def log_message(self, fmt, *args):
        # Avoid dumping API query values or SKU in HTTP access logs.
        print("%s - %s" % (self.address_string(), str(args[1]) if len(args) > 1 else "request"))

    def authorize(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            token = cookie["dem_workspace"].value if "dem_workspace" in cookie else ""
        except Exception:
            token = ""
        self.new_workspace = not bool(re.fullmatch(r"[0-9a-f]{32}", token))
        if self.new_workspace:
            token = uuid.uuid4().hex
        self.user = "browser-" + token
        self.workspace_token = token
        return True

    def send_bytes(self, payload, content_type, filename=None, status=200):
        self.send_response(status)
        if getattr(self, "new_workspace", False):
            self.send_header(
                "Set-Cookie",
                "dem_workspace="
                + self.workspace_token
                + "; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax",
            )
        self.send_header("X-DEM-App", "DEM-Workspace")
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' blob: data: https://mms.img.susercontent.com; media-src 'self' blob:; style-src 'self'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'",
        )
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, obj, status=200):
        self.send_bytes(
            json.dumps(obj, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
            status=status,
        )

    def fail(self, message, status=400):
        self.send_json({"error": str(message)}, status)

    def read_body(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Content-Length không hợp lệ")
        if size <= 0 or size > self.context.max_bytes:
            raise ValueError("Tệp/dữ liệu quá lớn hoặc rỗng.")
        return self.rfile.read(size)

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def dispatch(self, verb):
        with wms_sessions.controller_scope(self.context.controller):
            return self._dispatch(verb)

    def _dispatch(self, verb):
        if not self.authorize():
            return
        request = urlsplit(self.path)
        path = request.path
        query = parse_qs(request.query)
        context_token = wms_sessions.request_owner.set(self.user)
        try:
            handler = self.ROUTES.get((verb, path))
            if handler:
                return handler(self, path, query)
            if verb == "GET":
                history = re.fullmatch(r"/api/history/([0-9a-f-]{36})(/xlsx)?", path)
                if history:
                    return self.get_history_entry(history)
                return self.serve_asset(path)
            return self.fail("Không tồn tại.", 404)
        except (ValueError, KeyError, zipfile.BadZipFile, ET.ParseError) as exc:
            return self.fail(str(exc))
        except Exception:
            return self.fail("Lỗi máy chủ. Kiểm tra nhật ký server.", 500)
        finally:
            wms_sessions.request_owner.reset(context_token)

    def get_sku_detail(self, path, query):
        site, sku = product_image_key(query.get("site", [""])[0], query.get("sku", [""])[0])
        with closing(sqlite3.connect(self.context.repository.database)) as cx, cx:
            cached = cx.execute(
                "SELECT payload,updated FROM sku_detail_cache WHERE site=? AND sku=?",
                (site, sku),
            ).fetchone()
        if not wms_sessions.personal() and cached and query.get("refresh", ["0"])[0] != "1":
            age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(cached[1])
            if age.total_seconds() < 1800:
                return self.send_json(json.loads(cached[0]))
        with wms_sessions.warehouse_scope(site):
            result = sku_details.fetch(site, sku, self.context.max_bytes)
        if wms_sessions.personal():
            return self.send_json(result)
        with (
            self.context.repository.lock,
            closing(sqlite3.connect(self.context.repository.database)) as cx,
            cx,
        ):
            cx.execute(
                "INSERT INTO sku_detail_cache(site,sku,payload,updated) VALUES(?,?,?,?) ON CONFLICT(site,sku) DO UPDATE SET payload=excluded.payload,updated=excluded.updated",
                (
                    site,
                    sku,
                    json.dumps(result),
                    dt.datetime.now(dt.timezone.utc).isoformat(),
                ),
            )
        return self.send_json(result)

    def list_product_images(self, path, query):
        site = query.get("site", [""])[0]
        if site not in SITE_SET:
            return self.fail("Kho không hợp lệ.")
        with closing(sqlite3.connect(self.context.repository.database)) as cx, cx:
            items = [
                {"sku": r[0], "revision": r[1]}
                for r in cx.execute("SELECT sku,revision FROM product_images WHERE site=?", (site,))
            ]
        return self.send_json({"site": site, "items": items})

    def get_product_image(self, path, query):
        site, sku = product_image_key(query.get("site", [""])[0], query.get("sku", [""])[0])
        with closing(sqlite3.connect(self.context.repository.database)) as cx, cx:
            record = cx.execute(
                "SELECT content,mime FROM product_images WHERE site=? AND sku=?",
                (site, sku),
            ).fetchone()
        if not record:
            return self.fail("SKU chưa có ảnh.", 404)
        return self.send_bytes(record[0], record[1])

    def wms_personal_status(self, path, query):
        return self.send_json(
            {
                "app": "DEM-Workspace",
                "mode": "personal" if wms_sessions.personal() else "server",
                "sites": wms_sessions.status(self.user),
            }
        )

    def wms_login(self, path, query):
        if self.context.controller is None:
            return self.fail("Ứng dụng desktop chưa sẵn sàng.", 503)
        result = self.context.controller.login_wms()
        return self.send_json(result, 200 if result.get("ok") else 409)

    def wms_connect(self, path, query):
        if self.context.controller is None:
            return self.fail("Ứng dụng desktop chưa sẵn sàng.", 503)
        result = self.context.controller.connect_wms()
        return self.send_json(result, 200 if result.get("ok") else 409)

    def get_status(self, path, query):
        return self.send_json(
            {
                "configured": {
                    s: (
                        wms_sessions.available(s, self.user)
                        if wms_sessions.personal()
                        else bool(os.environ.get("COMPANY_API_" + s + "_URL", ""))
                    )
                    for s in SITE_SET
                },
                "sku_detail_configured": {s: sku_details.configured(s) for s in SITE_SET},
                "max_search_rows": self.context.max_rows,
                "version": "2.0-desktop",
                "current_user": self.user,
                "multi_user": False,
                "cell_list_upload_requires_admin": False,
            }
        )

    def get_cell_list(self, path, query):
        return self.send_json(self.context.repository.cell_list_summary(query.get("site", [""])[0]))

    def get_cell_list_rows(self, path, query):
        return self.send_json(
            self.context.repository.cell_list_rows(
                query.get("site", [""])[0], query.get("version_id", [""])[0]
            )
        )

    def get_draft(self, path, query):
        return self.send_json(
            self.context.repository.load_draft(query.get("site", [""])[0], self.user)
        )

    def get_catalog(self, path, query):
        site = query.get("site", [""])[0]
        if site not in SITE_SET:
            return self.fail("Chỉ có hai kho VNDL / VNDB.")
        url = os.environ.get("COMPANY_API_" + site + "_URL", "")
        if wms_sessions.personal():
            url = "https://wms.ssc.shopee.vn" + wms.PATH
        if not url:
            return self.fail("Chưa cấu hình API của " + site + ". Hãy nhập Excel/CSV.", 409)
        if urlsplit(url).path == wms.PATH:
            if wms_sessions.personal():
                with wms_sessions.warehouse_scope(site):
                    wms_sessions.credentials(site)
                    result = inventory_source.fetch(
                        site,
                        self.context.max_rows,
                        self.context.max_bytes,
                        query.get("sku", [""])[0],
                    )
            else:
                result = inventory_source.fetch(
                    site, self.context.max_rows, self.context.max_bytes, query.get("sku", [""])[0]
                )
            return self.send_json(result)
        scheme = urlsplit(url).scheme
        if scheme != "https" and not (
            scheme == "http" and os.environ.get("ALLOW_HTTP_COMPANY_API") == "1"
        ):
            return self.fail("API phải dùng HTTPS (trừ khi IT cho phép HTTP nội bộ).", 400)
        headers = {"Accept": "application/json", "User-Agent": "DEMWeb/0.1"}
        bearer = os.environ.get("COMPANY_API_BEARER_TOKEN", "")
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        company_header = os.environ.get("COMPANY_API_HEADER", "")
        company_value = os.environ.get("COMPANY_API_HEADER_VALUE", "")
        if company_header and company_value and re.fullmatch(r"[A-Za-z0-9-]+", company_header):
            headers[company_header] = company_value
        request = Request(url, headers=headers, method="GET")
        try:
            with urlopen(request, timeout=20) as response:
                if int(response.headers.get("Content-Length", "0")) > self.context.max_bytes:
                    return self.fail("API trả về quá nhiều dữ liệu. Cần phân trang.", 413)
                data = response.read(self.context.max_bytes + 1)
                if len(data) > self.context.max_bytes:
                    return self.fail("API trả về quá nhiều dữ liệu. Cần phân trang.", 413)
        except HTTPError as exc:
            return self.fail("API công ty trả về HTTP " + str(exc.code), 502)
        except (URLError, TimeoutError) as exc:
            return self.fail(
                "Chưa kết nối được API công ty: "
                + str(exc.reason if isinstance(exc, URLError) else exc),
                502,
            )
        payload = json.loads(data.decode("utf-8-sig"))
        rows = normalize_catalog(payload, self.context.max_rows)
        return self.send_json({"rows": rows, "source": "Company API", "count": len(rows)})

    def get_monthly_ledger(self, path, query):
        site = query.get("site", [""])[0]
        if site not in SITE_SET:
            return self.fail("Kho không hợp lệ.")
        selected = monthly_ledger.period(query.get("period", [""])[0])
        canonical = json.loads(
            (self.context.public_dir / "schema.json").read_text(encoding="utf-8")
        )["headers"]
        with closing(sqlite3.connect(self.context.repository.database)) as cx, cx:
            result = monthly_ledger.collect(
                cx,
                site,
                selected,
                canonical,
                query.get("term", [""])[0] if path == "/api/monthly-ledger" else "",
            )
        if path.endswith("/xlsx"):
            if not result["items"]:
                return self.fail("Tháng này chưa có dữ liệu để xuất.")
            return self.send_bytes(
                create_xlsx(canonical, [r["values"] for r in result["items"]]),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "SO_KIEM_HANG_" + site + "_" + selected + ".xlsx",
            )
        page = max(0, int(query.get("page", ["0"])[0]))
        total = len(result["items"])
        pages = max(1, (total + 99) // 100)
        page = min(page, pages - 1)
        return self.send_json(
            dict(
                api_version=2,
                site=site,
                period=selected,
                total=total,
                page=page,
                pages=pages,
                items=result["items"][page * 100 : (page + 1) * 100],
                periods=result["periods"],
                invalid_date=result["invalid_date"],
            )
        )

    def list_history(self, path, query):
        site = query.get("site", [""])[0]
        if site not in SITE_SET:
            return self.fail("Kho không hợp lệ.")
        with closing(sqlite3.connect(self.context.repository.database)) as cx, cx:
            items = [
                dict(zip(("id", "title", "created", "row_count", "cell_list_version_id"), row))
                for row in cx.execute(
                    "SELECT id,title,created,row_count,cell_list_version_id FROM sessions WHERE site=? ORDER BY created DESC LIMIT 100",
                    (site,),
                )
            ]
        return self.send_json({"items": items})

    def put_product_image(self, path, query):
        return self.send_json(
            self.context.repository.save_product_image(
                query.get("site", [""])[0], query.get("sku", [""])[0], self.read_body()
            )
        )

    def upload_cell_list(self, path, query):
        site = query.get("site", [""])[0]
        period = query.get("period", [""])[0]
        original_name = query.get("filename", ["Cell_list.26.xlsx"])[0]
        filename = re.split(r"[\\/]", original_name)[-1].strip()[:120]
        if site not in SITE_SET:
            return self.fail("Kho không hợp lệ.")
        if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", period):
            return self.fail("Tháng áp dụng phải có dạng YYYY-MM.")
        if not filename.lower().endswith(".xlsx"):
            return self.fail(
                "Chỉ hỗ trợ file .xlsx. Hãy tải xuống dạng Microsoft Excel từ Google Sheets."
            )
        parsed = read_cell_list_xlsx(self.read_body(), site)
        version_id, existed = self.context.repository.save_cell_list_draft(
            site,
            period,
            "Excel upload: " + filename,
            parsed["sheet"],
            parsed["rows"],
            parsed["width"],
        )
        self.context.repository.activate_cell_list(site, version_id)
        return self.send_json(
            {
                "version_id": version_id,
                "existing": existed,
                "row_count": parsed["row_count"],
                "col_count": parsed["width"],
                "sheet": parsed["sheet"],
                "message": "Đã lưu và áp dụng Cell List cho " + site + ".",
                "summary": self.context.repository.cell_list_summary(site),
            }
        )

    def activate_cell_version(self, path, query):
        payload = json.loads(self.read_body())
        site, version_id = payload.get("site", ""), payload.get("version_id", "")
        if site not in SITE_SET or not re.fullmatch(r"[a-f0-9-]{36}", version_id):
            return self.fail("Kho hoặc phiên bản không hợp lệ.")
        self.context.repository.activate_cell_list(site, version_id)
        return self.send_json({"summary": self.context.repository.cell_list_summary(site)})

    def put_draft(self, path, query):
        return self.send_json(
            self.context.repository.save_draft(json.loads(self.read_body()), self.user)
        )

    def parse_upload(self, path, query):
        filename = query.get("filename", [""])[0]
        source = self.read_body()
        if filename.lower().endswith(".csv"):
            return self.send_json({"sheet": "", "rows": read_csv(source, self.context.max_rows)})
        if filename.lower().endswith(".xlsx"):
            sheet = query.get("sheet", [None])[0]
            return self.send_json(read_xlsx(source, sheet, max_rows=self.context.max_rows))
        return self.fail("Chỉ hỗ trợ .csv và .xlsx.")

    def export_inventory(self, path, query):
        headers, rows = values_as_rows(json.loads(self.read_body()))
        data = create_xlsx(headers, rows)
        return self.send_bytes(
            data,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "DEM_Dame_BF.xlsx",
        )

    def change_ledger_row(self, path, query):
        payload = json.loads(self.read_body())
        site = payload.get("site")
        if site not in SITE_SET:
            return self.fail("Kho không hợp lệ.")
        canonical = json.loads(
            (self.context.public_dir / "schema.json").read_text(encoding="utf-8")
        )["headers"]
        with (
            self.context.repository.lock,
            closing(sqlite3.connect(self.context.repository.database)) as cx,
            cx,
        ):
            cx.execute("BEGIN IMMEDIATE")
            result = monthly_ledger.mutate_row(
                cx, site, payload, canonical, delete=path.endswith("/delete")
            )
        return self.send_json(result)

    def update_ledger_notes(self, path, query):
        payload = json.loads(self.read_body())
        site = payload.get("site")
        if site not in SITE_SET:
            return self.fail("Kho không hợp lệ.")
        with (
            self.context.repository.lock,
            closing(sqlite3.connect(self.context.repository.database)) as cx,
            cx,
        ):
            cx.execute("BEGIN IMMEDIATE")
            result = monthly_ledger.edit_notes(cx, site, payload)
        return self.send_json(result)

    def save_history(self, path, query):
        payload = json.loads(self.read_body())
        site = payload.get("site")
        title = str(payload.get("title", "")).strip()[:120]
        if site not in SITE_SET:
            return self.fail("Kho không hợp lệ.")
        headers, rows = values_as_rows(payload)
        if not rows:
            return self.fail("Phiên DEM chưa có dữ liệu để lưu.")
        save_key = payload.get("save_key")
        if payload.get("monthly_ledger"):
            monthly_ledger.validate_rows(headers, rows)
            if not isinstance(save_key, str) or not re.fullmatch(r"[a-zA-Z0-9-]{16,80}", save_key):
                return self.fail("Mã lượt lưu không hợp lệ.")
        else:
            save_key = None
        if not title:
            title = site + " " + dt.datetime.now().strftime("%d/%m/%Y %H:%M")
        sid = str(uuid.uuid4())
        stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        # Freeze exact Cell List snapshot used when this scanning session started.
        cell_version = payload.get("cell_list_version_id")
        if cell_version:
            with closing(sqlite3.connect(self.context.repository.database)) as cx, cx:
                found = cx.execute(
                    "SELECT 1 FROM cell_list_versions WHERE id=? AND site=?",
                    (cell_version, site),
                ).fetchone()
            if not found:
                return self.fail("Phiên bản Cell List không thuộc kho này.")
        elif "cell_list_version_id" not in payload:
            # Legacy client only: new clients explicitly send null if no snapshot was active.
            with closing(sqlite3.connect(self.context.repository.database)) as cx, cx:
                found = cx.execute(
                    "SELECT id FROM cell_list_versions WHERE site=? AND is_active=1",
                    (site,),
                ).fetchone()
            cell_version = found[0] if found else None
        contents = json.dumps(
            {"headers": headers, "rows": rows, "cell_list_version_id": cell_version},
            ensure_ascii=False,
        )
        with (
            self.context.repository.lock,
            closing(sqlite3.connect(self.context.repository.database)) as cx,
            cx,
        ):
            if save_key:
                prior = cx.execute(
                    "SELECT id,rows_json,row_count,title FROM sessions WHERE site=? AND save_key=?",
                    (site, save_key),
                ).fetchone()
                if prior:
                    if json.loads(prior[1]) != json.loads(contents):
                        return self.fail("Lượt lưu đã tồn tại nhưng dữ liệu khác. Không lưu trùng.")
                    return self.send_json(
                        {
                            "id": prior[0],
                            "title": prior[3],
                            "row_count": prior[2],
                            "already_saved": True,
                        }
                    )
            cx.execute(
                "INSERT INTO sessions(id,site,title,created,rows_json,row_count,cell_list_version_id,save_key,created_by) VALUES (?,?,?,?,?,?,?,?,?)",
                (sid, site, title, stamp, contents, len(rows), cell_version, save_key, self.user),
            )
        return self.send_json(
            {
                "id": sid,
                "title": title,
                "row_count": len(rows),
                "cell_list_version_id": cell_version,
            },
            201,
        )

    def get_qr(self, path, query):
        data = json.loads(self.read_body())
        value = str(data.get("text", ""))
        if not value or len(value) > 400:
            return self.fail("QR trống hoặc quá dài.")
        try:
            import qrcode
        except ImportError:
            return self.fail("Máy chủ chưa cài qrcode[pil].", 501)
        img = qrcode.make(value)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return self.send_bytes(buf.getvalue(), "image/png")

    def get_history_entry(self, match):
        sid = match.group(1)
        with closing(sqlite3.connect(self.context.repository.database)) as cx, cx:
            entry = cx.execute(
                "SELECT site,title,created,rows_json FROM sessions WHERE id=?", (sid,)
            ).fetchone()
        if entry is None:
            return self.fail("Không tìm thấy phiên lưu.", 404)
        site, title, created, raw = entry
        payload = json.loads(raw)
        if match.group(2):
            headers, rows = values_as_rows(payload)
            return self.send_bytes(
                create_xlsx(headers, rows),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                f"DEM_{site}_{sid[:8]}.xlsx",
            )
        return self.send_json(
            {"site": site, "title": title, "created": created, "session": payload}
        )

    # Serve only whitelisted files under public dir.

    def serve_asset(self, path):
        name = path.lstrip("/") or "index.html"
        if name not in PUBLIC_ASSETS:
            return self.fail("Không tồn tại.", 404)
        file = self.context.public_dir / name
        if not file.exists():
            return self.fail("Không tìm thấy file giao diện.", 404)
        content_type = {".mjs": "application/javascript", ".wasm": "application/wasm"}.get(file.suffix) or mimetypes.guess_type(name)[0] or "application/octet-stream"
        return self.send_bytes(
            file.read_bytes(),
            content_type
            + (
                "; charset=utf-8"
                if content_type.startswith(("text/", "application/json", "application/javascript"))
                else ""
            ),
        )

    ROUTES = {
        ("GET", "/api/wms/session/status"): wms_personal_status,
        ("POST", "/api/wms/session/login"): wms_login,
        ("POST", "/api/wms/session/connect"): wms_connect,
        ("GET", "/api/wms/sku-detail"): get_sku_detail,
        ("GET", "/api/product-images"): list_product_images,
        ("GET", "/api/product-image"): get_product_image,
        ("GET", "/api/status"): get_status,
        ("GET", "/api/cell-list"): get_cell_list,
        ("GET", "/api/cell-list/rows"): get_cell_list_rows,
        ("GET", "/api/draft"): get_draft,
        ("GET", "/api/catalog"): get_catalog,
        ("GET", "/api/monthly-ledger"): get_monthly_ledger,
        ("GET", "/api/monthly-ledger/xlsx"): get_monthly_ledger,
        ("GET", "/api/history"): list_history,
        ("POST", "/api/product-image"): put_product_image,
        ("POST", "/api/cell-list/upload"): upload_cell_list,
        ("POST", "/api/cell-list/activate"): activate_cell_version,
        ("POST", "/api/draft"): put_draft,
        ("POST", "/api/parse"): parse_upload,
        ("POST", "/api/export"): export_inventory,
        ("POST", "/api/monthly-ledger/row"): change_ledger_row,
        ("POST", "/api/monthly-ledger/delete"): change_ledger_row,
        ("POST", "/api/monthly-ledger/notes"): update_ledger_notes,
        ("POST", "/api/history"): save_history,
        ("POST", "/api/qr"): get_qr,
    }
