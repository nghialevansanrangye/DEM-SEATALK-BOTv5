"""Arriving use case: fast durable intake, one background batch, no blind POST replay."""

import re
import threading

from .arriving_repository import ArrivingRepository
from .arriving_wms import ArrivalError, ArrivalRejected
from . import arriving_files


class ArrivingService:
    def __init__(self, path, gateway):
        self.repository = ArrivingRepository(path)
        self.gateway = gateway
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.closed = False

    def request(self, action, payload):
        if not isinstance(payload, dict):
            raise ValueError("Dữ liệu Arriving không hợp lệ.")
        with self.lock:
            if self.closed:
                raise ValueError("Arriving đã dừng.")
            account = self.gateway.account()
            running = self.thread is not None and self.thread.is_alive()
            message = ""
            if action == "import":
                return {"ok": True, "codes": arriving_files.preview(payload)}
            if action in ("export", "template"):
                return {
                    "ok": True,
                    **arriving_files.workbook(self.repository.rows(account), action == "template"),
                }
            if action == "add":
                codes = payload.get("codes")
                site, quality, carrier = (payload.get(k) for k in ("site", "quality", "carrier"))
                if (
                    site not in ("AUTO", "VNDL", "VNDB")
                    or quality not in ("Good", "Damage")
                    or carrier not in ("SPX", "GHN", "OTHER")
                ):
                    raise ValueError("Chọn kho, tình trạng kiện và nhà vận chuyển hợp lệ.")
                if not isinstance(codes, list) or not 1 <= len(codes) <= 500:
                    raise ValueError("Mỗi lần thêm từ 1 đến 500 vận đơn.")
                if any(
                    not isinstance(c, str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{5,79}", c.strip())
                    for c in codes
                ):
                    raise ValueError("Vận đơn cần 6–80 ký tự chữ, số hoặc dấu gạch ngang.")
                codes = list(dict.fromkeys(c.strip().upper() for c in codes))
                count = self.repository.add(account, codes, site, quality, carrier)
                message = f"Đã lưu {count} đơn mới · {len(codes) - count} mã đã có."
            elif action in ("run", "retry"):
                if running:
                    raise ValueError("Arriving đang chạy; đơn mới chờ lượt tiếp theo.")
                states = (
                    {"error", "uncertain"}
                    if action == "retry"
                    else {"pending", "error", "uncertain"}
                )
                rows = [r for r in self.repository.rows(account) if r["state"] in states]
                if rows:
                    self.stop_event.clear()
                    self.thread = threading.Thread(
                        target=self._run, args=(rows,), daemon=True, name="DEM-Arriving"
                    )
                    self.thread.start()
                    running = True
                    message = f"Đang xử lý {len(rows)} đơn; có thể tiếp tục scan."
            elif action == "stop":
                self.stop_event.set()
                message = "Sẽ dừng sau đơn hiện tại."
            elif action == "archive":
                self.repository.archive_done(account)
            elif action == "edit":
                if running or payload.get("quality") not in ("Good", "Damage"):
                    raise ValueError("Dừng lượt chạy trước khi sửa Good/Damage.")
                self.repository.edit(account, str(payload.get("id", "")), payload["quality"])
            elif action == "remove":
                if running:
                    raise ValueError("Dừng lượt Arriving trước khi xóa đơn.")
                self.repository.remove(account, str(payload.get("id", "")))
            elif action != "status":
                raise ValueError("Thao tác Arriving không hợp lệ.")
            return {
                "ok": True,
                "account": account,
                "running": running,
                "message": message,
                "rows": self.repository.rows(account),
            }

    def _run(self, rows):
        for row in rows:
            if self.stop_event.is_set():
                break
            try:
                if self.gateway.account() != row["account"]:
                    break
                self._process(row)
            except Exception as error:
                # No raw exception/URL/cookie reaches the UI. A committed receipt
                # remains authoritative even if saving the final outcome failed.
                try:
                    current = next(
                        r for r in self.repository.rows(row["account"]) if r["id"] == row["id"]
                    )
                    uncertain = current["state"] in ("submitting", "uncertain")
                    self.repository.update(
                        row["id"],
                        state="uncertain" if uncertain else "error",
                        message=(
                            "Chưa rõ kết quả; cần đối chiếu WMS."
                            if uncertain
                            else (
                                str(error)
                                if isinstance(error, ArrivalError)
                                else "Chưa xử lý được; kiểm tra kết nối WMS rồi thử lại."
                            )
                        ),
                    )
                except Exception:
                    self.stop_event.set()

    def _process(self, row):
        repo = self.repository
        uncertain = row["state"] in ("uncertain", "submitting")
        repo.update(
            row["id"], state="uncertain" if uncertain else "checking", message="Đang đối chiếu WMS…"
        )
        sites = [row["site"] or row["requested_site"]]
        if sites == ["AUTO"]:
            sites = [s for s in ("VNDL", "VNDB") if row["code"].startswith("RI" + s)] or [
                "VNDL",
                "VNDB",
            ]
        found = []
        for site in sites:
            with self.gateway.scope(site, row["account"]) as api:
                if uncertain:
                    confirmed = api.confirmed(row["code"], site, row["asn"])
                    if confirmed:
                        repo.finish(row, "accepted", "done", "WMS đã xác nhận Arrive.")
                    else:
                        repo.update(
                            row["id"],
                            state="uncertain",
                            message="Chưa xác minh được lần gửi trước; không gửi lại. Kiểm tra trên WMS rồi thử đối chiếu lại.",
                        )
                    return
                try:
                    result = api.scan(row["code"], site)
                except ArrivalRejected:
                    confirmed = api.confirmed(row["code"], site)
                    if confirmed:
                        found.append((site, {"asn": confirmed, "channel": ""}, True))
                    continue
                found.append((site, result, False))
        if len(found) != 1:
            repo.update(
                row["id"],
                state="error",
                message="Không tìm thấy duy nhất một ASN trong kho đã chọn. Kiểm tra đơn/kho trên WMS.",
            )
            return
        site, result, already = found[0]
        row.update(site=site, **result)
        repo.update(row["id"], site=site, **result)
        if already:
            repo.update(
                row["id"], state="done", message="Đã Arrive trước đó (WMS có task QC đúng ASN)."
            )
            return
        if self.stop_event.is_set():
            repo.update(row["id"], state="pending", message="Đã dừng trước khi gửi.")
            return
        with self.gateway.scope(site, row["account"]) as api:
            receipt = repo.reserve(row)
            if receipt == "accepted":
                repo.update(
                    row["id"], state="done", message="ASN đã xác nhận trong DEM; không gửi lại."
                )
                return
            if receipt == "uncertain":
                repo.update(
                    row["id"],
                    state="uncertain",
                    message="ASN có lần gửi chưa rõ kết quả; bấm Chạy để đối chiếu.",
                )
                return
            try:
                api.accept(row["asn"], row["channel"], row["quality"])
            except ArrivalRejected as error:
                repo.finish(row, "rejected", "error", str(error))
            except Exception:
                repo.update(
                    row["id"],
                    state="uncertain",
                    message="Mất phản hồi sau khi gửi; bấm Chạy để đối chiếu, không gửi lại tự động.",
                )
            else:
                repo.finish(row, "accepted", "done", "Arrive thành công.")

    def close(self):
        with self.lock:
            self.closed = True
            self.stop_event.set()
        # Finish the current bounded WMS operation before runtime releases its
        # process lock or shuts down the shared session transport.
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join()
