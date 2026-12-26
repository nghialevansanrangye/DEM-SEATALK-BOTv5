import unittest
import sqlite3
from contextlib import closing
from unittest.mock import Mock, patch
from dem_bot.qc_arrival import preview
from dem_bot.commands import CommandError
from dem_bot import ri_qc
from dem_bot.qc_arrival import admit


class ArrivalPreviewTests(unittest.TestCase):
    def test_arrival_refresh_preserves_inspection_and_declaration(self):
        with closing(sqlite3.connect(':memory:')) as cx:
            ri_qc.initialize(cx)
            flow = ri_qc.Flow(cx, 'owner', 'actor', {'site': 'VNDL'})
            flow.progress = Mock()
            flow.save = Mock()
            order = dict(asn='RIVNDL1234', task='PRE-RIVNDL1234',
                         skus={'1_1': {'qty': 2}}, entries=[{'sku': '1_1', 'qty': 2}],
                         scan_token='checked', needs_arrival=True)
            def refresh(fresh, api, codes):
                fresh.draft['orders'][codes[0]] = dict(asn=codes[0], task='QC1234',
                                                      skus={'1_1': {'qty': 2}})
            with patch('dem_bot.qc_arrival.ArrivalConnection') as factory, \
                    patch.object(ri_qc.Flow, 'preview', refresh):
                factory.return_value.confirmed.side_effect = [False, True]
                factory.return_value.scan.return_value = {'asn': 'RIVNDL1234', 'channel': 1}
                admit(flow, Mock(), 'AWB', order)
                factory.return_value.accept.assert_called_once()
            self.assertEqual(order['task'], 'QC1234')
            self.assertEqual(order['inspection_task'], 'PRE-RIVNDL1234')
            self.assertEqual(order['scan_token'], 'checked')
            self.assertEqual(order['entries'][0]['qty'], 2)
            self.assertIsNotNone(flow.receipt('RIVNDL1234/arrival')[1])

    def test_incomplete_declaration_never_arrives(self):
        with closing(sqlite3.connect(':memory:')) as cx:
            ri_qc.initialize(cx)
            order = dict(needs_arrival=True, skus={'1_1': {'qty': 2}}, entries=[])
            flow = ri_qc.Flow(cx, 'owner', 'actor', {'site': 'VNDL'})
            with patch('dem_bot.qc_arrival.admit') as accept:
                with self.assertRaises(CommandError):
                    flow.run_order(Mock(), ['RIB1', '-'], 'AWB', order)
                accept.assert_not_called()

    def test_unknown_arrival_is_not_sent_again(self):
        with closing(sqlite3.connect(':memory:')) as cx:
            ri_qc.initialize(cx)
            flow = ri_qc.Flow(cx, 'owner', 'actor', {'site': 'VNDL'})
            flow.progress = Mock()
            cx.execute('INSERT INTO ri_qc_receipts VALUES(?,?,?,NULL)',
                       ('VNDL', 'RIVNDL1234/arrival', '{}'))
            cx.commit()
            with patch('dem_bot.qc_arrival.ArrivalConnection') as factory:
                factory.return_value.confirmed.return_value = False
                with self.assertRaises(CommandError):
                    admit(flow, Mock(), 'AWB', {'asn': 'RIVNDL1234'})
                factory.return_value.accept.assert_not_called()

    def test_combo_preview_is_read_only_and_has_component_quantities(self):
        api = Mock()
        def request(area, action, params=None, body=None):
            self.assertIsNone(body)
            self.assertEqual(area, 'riasn')
            if action == 'search_asn_detail':
                data = dict(inbound_id='RIVNDL1234', order_sn_list=['ORDER1234'])
            else:
                data = dict(total=1, list=[dict(sku_id='1_1', expect_qty=2, is_using_unit=False,
                    parent_sku_list=[dict(parent_sku_id='2_2', combine_qty=3, sku_name='component')])])
            return dict(retcode=0, data=data)
        api.ri_qc_request.side_effect = request
        result = preview(api, 'RIVNDL1234', 'VNDL', True)
        self.assertEqual(result['skus']['2_2']['qty'], 6)
        self.assertNotIn('1_1', result['skus'])
        self.assertTrue(result['needs_arrival'])
        api.arriving_request.assert_not_called()

    def test_wrong_asn_blocked(self):
        api = Mock()
        api.ri_qc_request.return_value = dict(retcode=0, data=dict(inbound_id='RIVNDB1234'))
        with self.assertRaises(CommandError):
            preview(api, 'RIVNDL1234', 'VNDL', False)
