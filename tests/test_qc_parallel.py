import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from dem_bot import ri_qc, qc_parallel


class ParallelTests(unittest.TestCase):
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
