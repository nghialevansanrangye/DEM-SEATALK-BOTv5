"""Bounded per-order QC workers with independent connections and durable merges."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
import json
import sqlite3
import threading
import time
from queue import Queue, Empty


def run(flow, api, baskets, workers):
    from . import ri_qc

    if workers not in (3, 5):
        ri_qc.fail('Số luồng QC không hợp lệ.')
    factory = getattr(api, 'qc_worker_session', None)
    if not callable(factory) or flow.data_dir is None:
        ri_qc.fail('Kết nối hiện tại chưa hỗ trợ Turbo QC.')
    database = flow.cx.execute('PRAGMA database_list').fetchone()[2]
    snapshot = json.loads(json.dumps(flow.draft))
    orders = [awb for awb, order in snapshot['orders'].items() if not order.get('done')]
    if len({snapshot['orders'][awb]['asn'] for awb in orders}) != len(orders):
        ri_qc.fail('Hai mã cùng ASN; chưa chạy Turbo để tránh ghi trùng.')
    stop = ri_qc._RUNS[(flow.owner, flow.actor)]
    pending = Queue()
    for awb in orders:
        pending.put(awb)
    pacing_lock = threading.Lock()
    cooldown_until = 0.0
    flow.draft.update(state='running', baskets=list(baskets))
    flow.save()

    class WorkerFlow(ri_qc.Flow):
        def save(self, *, history=True):
            # Merge this order only. Never overwrite another worker or batch flags.
            with self.cx:
                self.cx.execute('BEGIN IMMEDIATE')
                raw = self.repository.read_raw()
                latest = json.loads(raw)
                if latest['id'] != self.draft['id']:
                    ri_qc.fail('Lượt QC đã đổi; dừng worker.')
                for awb in self.draft['orders']:
                    latest['orders'][awb] = self.draft['orders'][awb]
                latest['revision'] = latest.get('revision', 0) + 1
                self.cx.execute('UPDATE ri_qc_drafts SET data=? WHERE owner=? AND actor=?',
                                (json.dumps(latest, ensure_ascii=False), self.owner, self.actor))

    def process(awb, connection):
        if stop.is_set():
            return
        with closing(sqlite3.connect(database, timeout=30)) as cx:
            draft = dict(snapshot, orders={awb: json.loads(json.dumps(snapshot['orders'][awb]))})
            worker = WorkerFlow(cx, flow.owner, flow.actor, draft)
            try:
                worker.run(connection, baskets)
            except ri_qc.CommandError as error:
                draft['orders'][awb]['error'] = draft['orders'][awb].get('error') or str(error)
                worker.save()
            except Exception:
                draft['orders'][awb]['error'] = 'Lỗi xử lý QC; kiểm tra WMS trước khi tiếp tục.'
                worker.save()
            return bool(draft['orders'][awb].get('error'))
    # The parent owns the warehouse transport lock. Clone on that thread;
    # cloning inside a worker deadlocks against the parent awaiting the pool.
    with ExitStack() as stack:
        connections = [stack.enter_context(factory()) for _ in range(min(workers, len(orders)))]
        def batch(index):
            nonlocal cooldown_until
            while not stop.is_set():
                with pacing_lock:
                    delay = max(0, cooldown_until - time.monotonic())
                if delay:
                    if stop.wait(delay):
                        return
                    continue
                try:
                    awb = pending.get_nowait()
                except Empty:
                    return
                started = time.monotonic()
                failed = process(awb, connections[index])
                # Pause new admissions briefly after errors/slow orders. Active
                # orders finish normally; no uncertain write is replayed here.
                if failed or time.monotonic() - started > 30:
                    with pacing_lock:
                        cooldown_until = max(cooldown_until, time.monotonic() + 2)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(batch, range(len(connections))))
    latest = json.loads(flow.repository.read_raw())
    flow.draft.clear()
    flow.draft.update(latest)
    flow.saved_data = json.dumps(latest, ensure_ascii=False)
    incomplete = sum(not flow.draft['orders'][awb].get('done') for awb in orders)
    flow.draft['state'] = 'paused' if incomplete else 'done'
    flow.save()
    return f'Turbo {workers} luồng: hoàn tất {len(orders) - incomplete}/{len(orders)} đơn; còn {incomplete} đơn. Các bước đã ghi được giữ lại.'
