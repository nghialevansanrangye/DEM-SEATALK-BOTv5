"""Durable QC drafts, scan confirmations and write ownership.

The browser is a view/cache. Draft updates merge only fields owned by their
caller, so a running batch cannot erase orders scanned for the next batch.
Receipts remain the authority for whether a reservation can be released.
"""

import json
import re
from typing import NoReturn

from .commands import CommandError


def conflict(message) -> NoReturn:
    raise CommandError("qc_state_conflict", message)


def initialize(cx):
    cx.executescript("""
      CREATE TABLE IF NOT EXISTS ri_qc_drafts (
        owner TEXT, actor TEXT, data TEXT NOT NULL, PRIMARY KEY(owner,actor));
      CREATE TABLE IF NOT EXISTS ri_qc_receipts (
        site TEXT, step TEXT, payload TEXT NOT NULL, response TEXT,
        PRIMARY KEY(site,step));
      CREATE TABLE IF NOT EXISTS ri_qc_reservations (
        site TEXT, task TEXT, draft TEXT NOT NULL, PRIMARY KEY(site,task));
      CREATE TABLE IF NOT EXISTS ri_qc_errors (
        site TEXT, step TEXT, retcode INTEGER NOT NULL, PRIMARY KEY(site,step));
      CREATE TABLE IF NOT EXISTS ri_qc_history (
        owner TEXT, actor TEXT, data TEXT NOT NULL, saved_at TEXT DEFAULT CURRENT_TIMESTAMP);
    """)


def scan_key(draft, awb, sku):
    order = draft["orders"][awb]
    parts = [draft["id"], draft["site"], order.get("inspection_task", order["task"]), awb, sku]
    # Existing drafts keep their old key for migration. Every new order gets a
    # token, including re-added orders with the same WMS task/SKU.
    if order.get("scan_token"):
        parts.append(order["scan_token"])
    return "|".join(parts)


def prune_scan_state(draft):
    state = draft.get("scan_state")
    if not state:
        return
    valid = {
        scan_key(draft, awb, sku): info["qty"]
        for awb, order in draft["orders"].items()
        for sku, info in order["skus"].items()
    }
    state["checked"] = {
        key: qty
        for key, qty in state.get("checked", {}).items()
        if key in valid and type(qty) is int and 0 <= qty <= valid[key]
    }
    if state.get("scanOrder") not in draft["orders"]:
        state["scanOrder"] = None


def has_writes(cx, site, order):
    return any(
        cx.execute(
            "SELECT 1 FROM ri_qc_receipts WHERE site=? AND substr(step,1,?)=? LIMIT 1",
            (site, len(prefix), prefix),
        ).fetchone()
        for prefix in (order["task"] + "/", order["asn"] + "/")
    )


def validate_confirmations(draft):
    checked = draft.get("scan_state", {}).get("checked", {})
    for awb, order in draft["orders"].items():
        if order.get("done") or (
            not order.get("local_edit") and "qc" in order.get("completed_stages", [])
        ):
            continue
        for sku, info in order["skus"].items():
            if checked.get(scan_key(draft, awb, sku), 0) != info["qty"]:
                conflict("Chưa kiểm đủ hàng: " + awb + " · SKU " + sku + ".")


def release_unwritten(cx, draft, order):
    """Called inside a transaction; accepted AND uncertain writes retain ownership."""
    if not has_writes(cx, draft["site"], order):
        cx.execute(
            "DELETE FROM ri_qc_reservations WHERE site=? AND task=? AND draft=?",
            (draft["site"], order["task"], draft["id"]),
        )


class QcRepository:
    def __init__(self, cx, owner, actor):
        self.cx, self.owner, self.actor = cx, owner, actor

    def read_raw(self):
        row = self.cx.execute(
            "SELECT data FROM ri_qc_drafts WHERE owner=? AND actor=?", (self.owner, self.actor)
        ).fetchone()
        return row[0] if row else None

    def recover_interrupted_run(self):
        """Clear only stale worker flags; caller holds the run lock with no live owner.

        Receipts, stage completion and physical inspection are untouched. Persist
        the repair so a subsequent scan save cannot resurrect the old run lock.
        """
        with self.cx:
            self.cx.execute("BEGIN IMMEDIATE")
            raw = self.read_raw()
            draft = json.loads(raw) if raw else None
            if draft is None or ("running_orders" not in draft and draft.get("state") != "running"):
                return raw
            draft.pop("running_orders", None)
            if draft.get("state") == "running":
                draft["state"] = "paused"
            draft["revision"] = draft.get("revision", 0) + 1
            raw = json.dumps(draft, ensure_ascii=False)
            self.cx.execute(
                "UPDATE ri_qc_drafts SET data=? WHERE owner=? AND actor=?",
                (raw, self.owner, self.actor),
            )
            return raw

    def save(self, draft, saved_data, *, run_order_ids=None, history=True):
        with self.cx:
            self.cx.execute("BEGIN IMMEDIATE")
            raw = self.read_raw()
            previous = json.loads(saved_data) if saved_data else None
            latest = json.loads(raw) if raw else None
            if previous is not None and (latest is None or latest["id"] != previous["id"]):
                conflict("Lượt QC vừa thay đổi ở cửa sổ khác; tải lại danh sách.")
            merged = json.loads(json.dumps(draft))
            if previous is not None:
                assert latest is not None
                merged = latest
                if run_order_ids is not None:
                    for awb in run_order_ids:
                        merged["orders"][awb] = draft["orders"][awb]
                    for key in ("state", "baskets", "running_orders"):
                        if key in draft:
                            merged[key] = draft[key]
                        else:
                            merged.pop(key, None)
                    if merged["state"] == "done" and any(
                        not o.get("done") for o in merged["orders"].values()
                    ):
                        merged["state"] = "draft"
                else:
                    for awb in set(previous["orders"]) | set(draft["orders"]):
                        before, after = previous["orders"].get(awb), draft["orders"].get(awb)
                        if before == after:
                            continue
                        if merged["orders"].get(awb) != before:
                            conflict("Đơn QC vừa thay đổi; tải lại danh sách trước khi sửa.")
                        if after is None:
                            merged["orders"].pop(awb, None)
                            release_unwritten(self.cx, previous, before)
                        else:
                            merged["orders"][awb] = after
                    for key in set(previous) | set(draft):
                        if key not in ("orders", "revision") and previous.get(key) != draft.get(
                            key
                        ):
                            if key in draft:
                                merged[key] = draft[key]
                            else:
                                merged.pop(key, None)
            prune_scan_state(merged)
            merged["revision"] = (latest or {}).get("revision", 0) + 1
            data = json.dumps(merged, ensure_ascii=False)
            if saved_data is None:
                changed = self.cx.execute(
                    "INSERT OR IGNORE INTO ri_qc_drafts VALUES(?,?,?)",
                    (self.owner, self.actor, data),
                ).rowcount
            else:
                if history:
                    self.cx.execute(
                        "INSERT INTO ri_qc_history(owner,actor,data) VALUES(?,?,?)",
                        (self.owner, self.actor, saved_data),
                    )
                changed = self.cx.execute(
                    "UPDATE ri_qc_drafts SET data=? WHERE owner=? AND actor=? AND data=?",
                    (data, self.owner, self.actor, raw),
                ).rowcount
            if changed != 1:
                conflict("Lượt QC vừa thay đổi ở cửa sổ khác; tải lại danh sách.")
        return merged, data

    def clear(self, saved_data):
        with self.cx:
            self.cx.execute("BEGIN IMMEDIATE")
            if self.read_raw() != saved_data:
                conflict("Lượt QC vừa thay đổi; chưa xóa.")
            draft = json.loads(saved_data)
            for order in draft["orders"].values():
                release_unwritten(self.cx, draft, order)
            self.cx.execute(
                "INSERT INTO ri_qc_history(owner,actor,data) VALUES(?,?,?)",
                (self.owner, self.actor, saved_data),
            )
            self.cx.execute(
                "DELETE FROM ri_qc_drafts WHERE owner=? AND actor=?", (self.owner, self.actor)
            )

    def save_scan_state(self, payload, *, running_orders=()):
        if not isinstance(payload, dict):
            conflict("Dữ liệu kiểm hàng không hợp lệ.")
        with self.cx:
            self.cx.execute("BEGIN IMMEDIATE")
            raw = self.read_raw()
            draft = json.loads(raw) if raw else None
            if not draft or (payload.get("draft_id"), payload.get("site")) != (
                draft["id"],
                draft["site"],
            ):
                conflict("Lượt QC vừa thay đổi; tải lại danh sách trước khi quét.")
            state = draft.get("scan_state", {})
            revision = state.get("revision", 0)
            if (
                type(payload.get("scan_revision")) is not int
                or payload["scan_revision"] != revision
            ):
                # A response may be lost after commit. Replaying that exact last
                # snapshot is read-only; a stale differing inspection still fails.
                fields = ("checked", "good", "dame", "scanOrder")
                if (
                    type(payload.get("scan_revision")) is int
                    and payload["scan_revision"] + 1 == revision
                    and all(payload.get(field) == state.get(field) for field in fields)
                ):
                    return draft
                conflict("Trạng thái kiểm hàng vừa đổi ở cửa sổ khác; tải lại danh sách.")
            checked = payload.get("checked")
            if not isinstance(checked, dict):
                conflict("Số lượng kiểm hàng không hợp lệ.")
            valid = {
                scan_key(draft, awb, sku): (awb, info["qty"])
                for awb, order in draft["orders"].items()
                for sku, info in order["skus"].items()
            }
            for key, qty in checked.items():
                if key not in valid or type(qty) is not int or not 0 <= qty <= valid[key][1]:
                    conflict("Đơn hoặc số lượng kiểm hàng đã thay đổi; tải lại danh sách.")
            running = set(running_orders) | set(draft.get("running_orders", []))
            for key, (awb, _) in valid.items():
                if awb in running and checked.get(key, 0) != state.get("checked", {}).get(key, 0):
                    conflict("Đơn đang chạy; chỉ kiểm các đơn chờ lượt sau.")
            baskets = []
            for field in ("good", "dame"):
                value = payload.get(field, "")
                if (
                    not isinstance(value, str)
                    or len(value) > 80
                    or not re.fullmatch(r"[A-Za-z0-9_-]*", value)
                ):
                    conflict("Mã rổ không hợp lệ.")
                baskets.append(value.upper())
            if running and any(
                baskets[i] != state.get(field, "") for i, field in enumerate(("good", "dame"))
            ):
                conflict("Lượt đang chạy; dừng trước khi đổi rổ.")
            active = payload.get("scanOrder")
            if active is not None and active not in draft["orders"]:
                conflict("Đơn đang chọn không còn trong lượt.")
            draft["scan_state"] = dict(
                checked=checked,
                good=baskets[0],
                dame=baskets[1],
                scanOrder=active,
                revision=revision + 1,
            )
            draft["revision"] = draft.get("revision", 0) + 1
            self.cx.execute(
                "UPDATE ri_qc_drafts SET data=? WHERE owner=? AND actor=?",
                (json.dumps(draft, ensure_ascii=False), self.owner, self.actor),
            )
        return draft

    def reclaim_orphan(self, draft, order):
        """Recover pre-upgrade unsent reservations only when their draft is gone."""
        with self.cx:
            self.cx.execute("BEGIN IMMEDIATE")
            row = self.cx.execute(
                "SELECT draft FROM ri_qc_reservations WHERE site=? AND task=?",
                (draft["site"], order["task"]),
            ).fetchone()
            if not row or row[0] == draft["id"] or has_writes(self.cx, draft["site"], order):
                return
            for (raw,) in self.cx.execute("SELECT data FROM ri_qc_drafts"):
                other = json.loads(raw)
                if other["id"] == row[0] and other["site"] == draft["site"]:
                    if any(o["task"] == order["task"] for o in other["orders"].values()):
                        return
            self.cx.execute(
                "DELETE FROM ri_qc_reservations WHERE site=? AND task=? AND draft=?",
                (draft["site"], order["task"], row[0]),
            )
