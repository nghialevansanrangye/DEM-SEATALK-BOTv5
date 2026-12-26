"""Read OMS before Arriving; admit only on Run and revalidate physical SKU counts."""

import json
import re
import uuid
import time

from .arriving_wms import ArrivalConnection, ArrivalError, asn_for_site


def preview(api, awb, site, default_good):
    from .ri_qc import call, rows, fail, sku_barcodes, integer

    if asn_for_site(awb, site):
        asn = awb
    else:
        try:
            asn = ArrivalConnection(api).scan(awb, site)['asn']
        except ArrivalError as error:
            fail(str(error))
    detail = call(api, 'riasn', 'search_asn_detail', params={'inbound_id': asn})
    if detail.get('inbound_id') != asn or not asn_for_site(asn, site):
        fail('Check đơn trả ASN khác đơn đang quét.')
    identifiers = set(detail.get('lm_tracking_number_list') or []) | {detail.get('return_tn'), asn}
    if awb not in identifiers:
        fail('Check đơn trả vận đơn không khớp.')
    orders = detail.get('order_sn_list')
    if not isinstance(orders, list) or not orders or len(orders) > 100 or any(
        not isinstance(value, str) or not re.fullmatch(r'[A-Z0-9]{5,40}', value) for value in orders
    ):
        fail('Check đơn thiếu mã đơn OMS hợp lệ.')
    skus = {}
    for order in dict.fromkeys(orders):
        for item in rows(api, 'riasn', 'get_oms_sku_list', {'inbound_id': asn, 'order_sn': order}):
            qty = integer(item.get('expect_qty'), 'expect_qty', 1)
            if item.get('is_using_unit') is not False:
                fail('Hàng cần UID; chưa hỗ trợ kiểm trước Arriving.')
            components = item.get('parent_sku_list') or []
            if not isinstance(components, list) or any(not isinstance(part, dict) for part in components):
                fail('Danh sách SKU thành phần OMS không hợp lệ.')
            parts = components or [item]
            for part in parts:
                sku = part.get('parent_sku_id') if components else item.get('sku_id')
                if not isinstance(sku, str) or not re.fullmatch(r'\d+_\d+', sku):
                    fail('Ánh xạ SKU OMS không hợp lệ.')
                count = qty * integer(part.get('combine_qty'), 'combine_qty', 1) if components else qty
                info = skus.setdefault(sku, dict(name=str(part.get('sku_name', '')), qty=0,
                    barcodes=sku_barcodes(part), images=part.get('images') or ([item['sku_image']] if item.get('sku_image') else []), lifecycle=0))
                info['qty'] += count
    if not skus:
        fail('Check đơn chưa có SKU để kiểm.')
    return dict(asn=asn, task='PRE-' + asn, skus=skus, entries=[
        dict(sku=sku, qty=info['qty'], kind='good', quality=0, qc_note='', judge_note='')
        for sku, info in skus.items()
    ] if default_good else [], needs_arrival=True, scan_token=uuid.uuid4().hex,
                barcode_version=4, return_reason=0)


def admit(flow, api, awb, order):
    from .ri_qc import Flow, fail

    connection = ArrivalConnection(api)
    site = flow.draft['site']
    asn = order['asn']
    key = asn + '/arrival'
    flow.progress('Arriving · kiểm tra')
    try:
        confirmed = connection.confirmed(awb, site, asn)
        if not confirmed:
            if flow.receipt(key):
                fail('Arriving đã gửi nhưng chưa xác minh được; không gửi lại.')
            target = connection.scan(awb, site)
            if target['asn'] != asn:
                fail('ASN Arriving khác bản đã kiểm hàng.')
            # Parcel quality is separate from item damage: never infer one from the other.
            payload = json.dumps(dict(asn=asn, channel=target['channel'], quality='Good'), sort_keys=True)
            with flow.cx:
                flow.cx.execute('INSERT INTO ri_qc_receipts VALUES(?,?,?,NULL)', (site, key, payload))
            connection.accept(asn, target['channel'], 'Good')
            confirmed = connection.confirmed(awb, site, asn)
            for _ in range(2):
                if confirmed:
                    break
                flow.progress('Arriving · chờ task QC')
                time.sleep(1)
                confirmed = connection.confirmed(awb, site, asn)
            if not confirmed:
                fail('WMS chưa xác nhận Arriving; giữ kết quả để kiểm tra, chưa QC.')
        if flow.receipt(key):
            with flow.cx:
                flow.cx.execute('UPDATE ri_qc_receipts SET response=? WHERE site=? AND step=?',
                                ('{"confirmed":true}', site, key))
    except ArrivalError as error:
        fail(str(error))
    # Build current QC metadata without persisting a second draft.
    class Inspection(Flow):
        def save(self, **kwargs):
            pass
    fresh_draft = dict(flow.draft, orders={})
    fresh = Inspection(flow.cx, flow.owner, flow.actor, fresh_draft)
    fresh.preview(api, [asn])
    updated = fresh_draft['orders'][asn]
    if updated.get('needs_arrival'):
        fail('Arriving đã xác nhận nhưng task QC chưa sẵn sàng; thử tiếp tục sau.')
    if {s: i['qty'] for s, i in order['skus'].items()} != {s: i['qty'] for s, i in updated['skus'].items()}:
        fail('SKU/số lượng sau Arriving khác bản đã kiểm. Cần kiểm tra lại trước QC.')
    updated.update(entries=order['entries'], scan_token=order['scan_token'], arrival_completed=True,
                   inspection_task=order.get('inspection_task', order['task']))
    order.clear()
    order.update(updated)
    flow.save()
