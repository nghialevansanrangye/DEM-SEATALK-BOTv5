// Minimal offline controller for QC browser regressions; no external requests.
window.installQcBrowserFixture = function () {
  const params = new URLSearchParams(location.search);
  let created = !params.has('empty');
  const delaySave = Number(params.get('delaySave') || 0);
  const copy = value => JSON.parse(JSON.stringify(value));
  const order = token => ({task: 'TASK-' + token, asn: 'ASN-' + token, scan_token: token,
    barcode_version: 4, skus: {'12_34': {qty: 2, name: 'Offline product', images: [], barcodes: ['1234']}},
    entries: [{sku: '12_34', kind: 'good', quality: '', qty: 2}]});
  let counter = 1;
  const state = {id: 'offline-draft', site: 'VNDL', state: 'draft', revision: 1,
    orders: created ? {SPXOLD: order('initial')} : {},
    scan_state: {revision: 0, checked: {}, good: 'RIBGOOD', dame: 'RIBDAME', scanOrder: null}};
  if(params.has('noScanState'))delete state.scan_state;
  window.qcTestCommands = [];
  window.qcTestState = state;
  window.qcTestResolve = () => ({status: 'unmatched'});
  window.fetch = async (url, options) => {
    const payload = JSON.parse(options.body).args[0];
    let result;
    if (url.endsWith('/save_qc_scan_state')) {
      if(delaySave)await new Promise(resolve => setTimeout(resolve, delaySave));
      if (payload.scan_revision !== (state.scan_state?.revision || 0)) {
        result = {ok: false, code: 'qc_state_conflict', error: 'Revision conflict'};
      } else {
        state.scan_state = {...payload, revision: (state.scan_state?.revision || 0) + 1};
        state.revision++;
        result = {ok: true, data: {qc_draft: copy(state)}};
      }
    } else if (url.endsWith('/execute')) {
      window.qcTestCommands.push(payload);
      if (payload.includes('SPXFAIL')) result = {ok: false, error: 'Order lookup failed'};
      else {
        let resolution;
        if (payload.startsWith('qc mã ')) {
          const [, , awb, code] = payload.split(' ');
          resolution = {...await window.qcTestResolve(awb, code), awb, code};
          if (resolution.status === 'matched') state.orders[awb].skus[resolution.sku].barcodes.push(code);
        } else if (payload.startsWith('qc xem ')) {
          created = true;
          const awb = payload.split(' ').at(-1);
          if (!state.orders[awb]) state.orders[awb] = order(String(counter++));
        } else if (payload.startsWith('qc bỏ ')) {
          delete state.orders[payload.split(' ').at(-1)];
        } else if (payload === 'qc xóa') {
          created = false;
          state.id = 'offline-draft-' + counter++;
          state.orders = {};
          state.scan_state = {revision: 0, checked: {}, good: '', dame: '', scanOrder: null};
        }
        state.revision++;
        result = {ok: true, data: {qc_draft: created ? copy(state) : null, qc_resolution: resolution}};
      }
    } else throw Error('Unexpected offline request: ' + url);
    return {ok: true, json: async () => copy(result)};
  };
};
