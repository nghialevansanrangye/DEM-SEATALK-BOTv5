"""Bounded per-order QC workers with independent connections and durable merges."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
import heapq
import json
import sqlite3
import threading
import time

MAX_LIST_RETRIES = 5


def _enable_wal(cx):
    try:
        cx.execute('PRAGMA journal_mode=WAL')
        cx.execute('PRAGMA synchronous=NORMAL')
    except sqlite3.DatabaseError:
        pass


def run(flow, api, baskets, workers):
    from . import ri_qc

    if workers not in (3, 5):
        ri_qc.fail('Số luồng QC không hợp lệ.')
    factory = getattr(api, 'qc_worker_session', None)
    if not callable(factory) or flow.data_dir is None:
        ri_qc.fail('Kết nối hiện tại chưa hỗ trợ Turbo QC.')
    database = flow.cx.execute('PRAGMA database_list').fetchone()[2]
    _enable_wal(flow.cx)
    snapshot = json.loads(json.dumps(flow.draft))
    orders = [awb for awb, order in snapshot['orders'].items() if not order.get('done')]
    if len({snapshot['orders'][awb]['asn'] for awb in orders}) != len(orders):
        ri_qc.fail('Hai mã cùng ASN; chưa chạy Turbo để tránh ghi trùng.')
    stop = ri_qc._RUNS[(flow.owner, flow.actor)]
    flow.draft.update(state='running', baskets=list(baskets))
    flow.save()

    queue_lock = threading.Lock()
    queue_cv = threading.Condition(queue_lock)
    # Heap items: (ready_at, seq, awb, list_retries)
    heap = [(0.0, i, awb, 0) for i, awb in enumerate(orders)]
    heapq.heapify(heap)
    next_seq = len(orders)
    in_flight = 0
    cooldown_until = 0.0
    receiving_lock = threading.Lock()

    class WorkerFlow(ri_qc.Flow):
        defer_receiving_retry = True

        def run_order(self, api, baskets, awb, order, stage=None):
            if stage != 'receiving':
                return super().run_order(api, baskets, awb, order, stage=stage)
            order['progress'] = 'Chờ lượt vào box'
            while not receiving_lock.acquire(timeout=0.2):
                if stop.is_set():
                    raise ri_qc.QcStopped()
            try:
                if stop.is_set():
                    raise ri_qc.QcStopped()
                # Keep ASN selection, all SKU reads/writes and reconciliation
                # together. Other orders must not mutate the same box mid-read.
                return super().run_order(api, baskets, awb, order, stage=stage)
            finally:
                receiving_lock.release()

        def progress(self, stage):
            if stop.is_set():
                raise ri_qc.QcStopped()
            # Keep micro-progress in memory during parallel runs to avoid
            # rewriting the full draft JSON on every HTTP step.
            for order in self.draft['orders'].values():
                if not order.get('done'):
                    order['progress'] = stage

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
                self.cx.execute(
                    'UPDATE ri_qc_drafts SET data=? WHERE owner=? AND actor=?',
                    (json.dumps(latest, ensure_ascii=False), self.owner, self.actor),
                )

    def process(cx, awb, connection, list_retries, scanned_baskets):
        if stop.is_set():
            return 'stopped'
        latest = json.loads(
            cx.execute(
                'SELECT data FROM ri_qc_drafts WHERE owner=? AND actor=?',
                (flow.owner, flow.actor),
            ).fetchone()[0]
        )
        draft = dict(latest, orders={awb: latest['orders'][awb]})
        draft['orders'][awb].pop('retry_receiving_list', None)
        worker = WorkerFlow(cx, flow.owner, flow.actor, draft)
        worker._scanned_baskets = scanned_baskets
        try:
            worker.run(connection, baskets)
            return 'ok'
        except ri_qc.CommandError as error:
            order = draft['orders'][awb]
            if order.get('retry_receiving_list') and list_retries < MAX_LIST_RETRIES:
                order['error'] = order.get('error') or str(error)
                worker.save()
                return 'retry_list'
            order['error'] = order.get('error') or str(error)
            worker.save()
            if isinstance(error, ri_qc.WmsReadInterrupted):
                return 'transient'
            return 'rejected'
        except Exception:
            draft['orders'][awb]['error'] = 'Lỗi xử lý QC; kiểm tra WMS trước khi tiếp tục.'
            worker.save()
            return 'transient'

    # The parent owns the warehouse transport lock. Clone on that thread;
    # cloning inside a worker deadlocks against the parent awaiting the pool.
    with ExitStack() as stack:
        connections = [stack.enter_context(factory()) for _ in range(min(workers, len(orders)))]

        def batch(index):
            nonlocal next_seq, in_flight, cooldown_until
            scanned_baskets = {}
            with closing(sqlite3.connect(database, timeout=30)) as cx:
                _enable_wal(cx)
                while not stop.is_set():
                    with queue_cv:
                        while True:
                            if stop.is_set():
                                return
                            now = time.monotonic()
                            if not heap:
                                if in_flight == 0:
                                    return
                                queue_cv.wait(timeout=0.5)
                                continue
                            ready_at = heap[0][0]
                            wait_until = max(ready_at, cooldown_until)
                            if wait_until > now:
                                queue_cv.wait(timeout=min(0.5, wait_until - now))
                                continue
                            _, _, awb, list_retries = heapq.heappop(heap)
                            in_flight += 1
                            break
                    started = time.monotonic()
                    outcome = process(cx, awb, connections[index], list_retries, scanned_baskets)
                    elapsed = time.monotonic() - started
                    with queue_cv:
                        in_flight -= 1
                        if outcome == 'retry_list':
                            delay = min(10.0, 2.0 * (list_retries + 1))
                            heapq.heappush(
                                heap, (time.monotonic() + delay, next_seq, awb, list_retries + 1)
                            )
                            next_seq += 1
                        elif outcome == 'transient' or elapsed > 30:
                            cooldown_until = max(cooldown_until, time.monotonic() + 2.0)
                        queue_cv.notify_all()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(batch, range(len(connections))))
        if stop.is_set():
            pass

    latest = json.loads(flow.repository.read_raw())
    flow.draft.clear()
    flow.draft.update(latest)
    flow.saved_data = json.dumps(latest, ensure_ascii=False)
    incomplete = sum(not flow.draft['orders'][awb].get('done') for awb in orders)
    flow.draft['state'] = 'paused' if incomplete else 'done'
    flow.save()
    return f'Turbo {workers} luồng: hoàn tất {len(orders) - incomplete}/{len(orders)} đơn; còn {incomplete} đơn. Các bước đã ghi được giữ lại.'
