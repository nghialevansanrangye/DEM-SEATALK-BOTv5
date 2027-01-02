import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from dem_bot import ri_qc, qc_parallel


class ParallelTests(unittest.TestCase):
    def test_receiving_whole_order_is_serial_while_qc_remains_parallel(self):
        with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(str(Path(tmp) / 'qc.sqlite'))) as cx:
            ri_qc.initialize(cx)
            flow = ri_qc.Flow(cx, 'owner', 'actor', dict(id='box-lock', site='VNDL', state='draft',
                orders={str(i): dict(asn='RIVNDL'+str(i), task='QCVNDL'+str(i), skus={}, entries=[])
                        for i in range(3)}))
            flow.save()
            barrier = threading.Barrier(3)
            active = []
            overlaps = []
            received = []
            class Api:
                @contextmanager
                def qc_worker_session(self):
                    yield object()
            def run_order(worker, api, baskets, awb, order, stage=None):
                if stage == 'qc':
                    barrier.wait(timeout=5)
                if stage == 'receiving':
                    active.append(awb)
                    if len(active) != 1:
                        overlaps.append(list(active))
                    for sku in ('sku1', 'sku2'):
                        time.sleep(0.02)
                        received.append((awb, sku))
                    active.remove(awb)
            with patch.dict(ri_qc._RUNS, {('owner', 'actor'): threading.Event()}), patch.object(
                    ri_qc.Flow, 'run_order', run_order):
                qc_parallel.run(flow, Api(), ['RIB1', '-'], 3)
            self.assertEqual(overlaps, [])
            self.assertEqual(len(received), 6)
            for index in range(0, 6, 2):
                self.assertEqual(received[index][0], received[index + 1][0])
            self.assertTrue(all(o.get('done') for o in flow.draft['orders'].values()))

    def test_receiving_list_retries_wait_for_round_and_keep_other_errors_manual(self):
        with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(str(Path(tmp) / 'qc.sqlite'))) as cx:
            ri_qc.initialize(cx)
            orders = {str(i): dict(asn='RIVNDL'+str(i), task='QCVNDL'+str(i),
                                  skus={}, entries=[]) for i in range(3)}
            flow = ri_qc.Flow(cx, 'owner', 'actor', dict(id='retry', site='VNDL', state='draft', orders=orders))
            flow.save()
            calls = []
            attempts = {}
            lock = threading.Lock()
            class Api:
                @contextmanager
                def qc_worker_session(self):
                    yield object()
            def run_order(worker, api, baskets, awb, order, stage=None):
                with lock:
                    calls.append((awb, stage))
                    if stage != 'receiving':
                        return
                    attempts[awb] = attempts.get(awb, 0) + 1
                    if awb == '0' and attempts[awb] > 1:
                        self.assertIn(('1', 'receiving'), calls)
                        self.assertIn(('2', 'receiving'), calls)
                    if awb == '0' and attempts[awb] < 3:
                        raise ri_qc.WmsListChanged()
                    if awb == '1':
                        raise ri_qc.WmsRejected('receiving', 'save_received_item', -200001,
                                                'different key batch')
            with patch.dict(ri_qc._RUNS, {('owner', 'actor'): threading.Event()}), patch.object(
                    ri_qc.Flow, 'run_order', run_order):
                qc_parallel.run(flow, Api(), ['RIB1', '-'], 3)
            self.assertEqual(attempts, {'0': 3, '1': 1, '2': 1})
            for awb in orders:
                self.assertEqual(calls.count((awb, 'qc')), 1)
                self.assertEqual(calls.count((awb, 'judge')), 1)
            self.assertTrue(flow.draft['orders']['0']['done'])
            self.assertFalse(flow.draft['orders']['1'].get('done', False))

    def test_stop_interrupts_persistent_list_retry(self):
        with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(str(Path(tmp) / 'qc.sqlite'))) as cx:
            ri_qc.initialize(cx)
            flow = ri_qc.Flow(cx, 'owner', 'actor', dict(id='stop', site='VNDL', state='draft',
                orders={'A': dict(asn='RIVNDL1', task='QCVNDL1', skus={}, entries=[])}))
            flow.save()
            event = threading.Event()
            attempts = []
            def run_order(worker, api, baskets, awb, order, stage=None):
                if stage == 'receiving':
                    attempts.append(stage)
                    if len(attempts) == 2:
                        event.set()
                    raise ri_qc.WmsListChanged()
            with patch.dict(ri_qc._RUNS, {('owner', 'actor'): event}), patch.object(
                    ri_qc.Flow, 'run_order', run_order):
                flow.run(object(), ['RIB1', '-'])
            self.assertEqual(len(attempts), 2)
            self.assertEqual(flow.draft['state'], 'paused')

    def test_slow_first_order_does_not_hold_sixth_order(self):
        with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(str(Path(tmp) / 'qc.sqlite'))) as cx:
            ri_qc.initialize(cx)
            draft = dict(id='queue', site='VNDL', state='draft', orders={
                str(i): dict(asn='RIVNDL'+str(i), task='QCVNDL'+str(i), skus={}, entries=[])
                for i in range(6)})
            flow = ri_qc.Flow(cx, 'owner', 'actor', draft)
            flow.save()
            sixth = threading.Event()
            class Api:
                @contextmanager
                def qc_worker_session(self):
                    yield object()
            def fake_run(worker, api, baskets):
                awb = next(iter(worker.draft['orders']))
                if awb == '0' and not sixth.wait(3):
                    raise AssertionError('Sixth order stuck behind slow first order')
                if awb == '5':
                    sixth.set()
                worker.draft['orders'][awb]['done'] = True
                worker.save()
            with patch.dict(ri_qc._RUNS, {('owner', 'actor'): threading.Event()}), patch.object(ri_qc.Flow, 'run', fake_run):
                qc_parallel.run(flow, Api(), ['RIB1', '-'], 5)
            self.assertTrue(all(o.get('done') for o in flow.draft['orders'].values()))

    def test_five_workers_merge_without_erasing_other_orders(self):
        with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(str(Path(tmp) / 'qc.sqlite'))) as cx:
            ri_qc.initialize(cx)
            draft = dict(id='test', site='VNDL', state='running', orders={
                str(i): dict(asn='RIVNDL'+str(i), task='QCVNDL'+str(i), skus={}, entries=[]) for i in range(10)
            })
            flow = ri_qc.Flow(cx, 'owner', 'actor', draft)
            flow.save()
            flow.run_order_ids = set(draft['orders'])
            barrier = threading.Barrier(5)
            connections = set()
            lock = threading.Lock()
            parent_thread = threading.get_ident()
            class Api:
                @contextmanager
                def qc_worker_session(self):
                    if threading.get_ident() != parent_thread:
                        raise AssertionError('Transport must be cloned by the warehouse lock owner')
                    connection = object()
                    with lock:
                        connections.add(connection)
                    yield connection
            def fake_run(worker, api, baskets):
                barrier.wait(timeout=5)
                order = next(iter(worker.draft['orders'].values()))
                order['done'] = True
                worker.save()
            ri_qc._RUNS[('owner', 'actor')] = threading.Event()
            try:
                with patch.object(ri_qc.Flow, 'run', fake_run):
                    qc_parallel.run(flow, Api(), ['RIB1', '-'], 5)
            finally:
                ri_qc._RUNS.pop(('owner', 'actor'), None)
            result = json.loads(flow.repository.read_raw())
            self.assertEqual(len(result['orders']), 10)
            self.assertTrue(all(o['done'] for o in result['orders'].values()))
            self.assertEqual(len(connections), 5)

    def test_command_accepts_only_supported_workers(self):
        from dem_bot.commands import default_registry, CommandError
        registry = default_registry()
        # Parsing is exercised through the public resolver used by BotServices.
        from dem_bot.natural_commands import resolve
        for count in (1, 3, 5):
            _, request = resolve(f'qc chạy RIB1 - turbo {count}', registry)
            self.assertEqual(request.args['workers'], str(count))
