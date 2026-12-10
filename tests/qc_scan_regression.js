// Run against qc-mode.js in an isolated browser page; no external API calls.
window.runQcFirstOrderRegression = async function () {
  const el = id => document.getElementById(id);
  const assert = (condition, message) => {if(!condition)throw Error(message);};
  const wait = async predicate => {
    for(let i=0;i<200;i++){
      if(predicate())return;
      await new Promise(resolve => setTimeout(resolve,10));
    }
    throw Error('Fresh draft UI did not settle');
  };
  const scan = code => {el('qCode').value=code;el('qScan').requestSubmit();};
  el('demMode').value='qc';
  el('demMode').dispatchEvent(new Event('change'));
  await wait(() => !el('qRun').disabled);
  assert(el('qRows').children.length===0,'Start with no draft');
  scan('SPXVN062122649775C');
  await wait(() => el('qRows').children.length===1 && !el('qRun').disabled);
  scan('1234');
  assert(el('qRows').children[0].children[5].textContent.includes('1 / 2'),
    'First order must remain selected while initial save is delayed');
  await wait(() => Object.values(window.qcTestState.scan_state?.checked || {}).includes(1));
  assert(window.qcTestState.scan_state.scanOrder==='SPXVN062122649775C',
    'First selection must be saved with inspection');
  scan('12_34');
  assert(el('qRows').children[0].children[5].textContent.includes('2 / 2'),
    'Next SKU after save still belongs to the first order');
  el('qClear').click();
  await wait(() => !el('qRows').children.length && !el('qRun').disabled);
  scan('SPXVN222B');scan('1234');
  await wait(() => !el('qRun').disabled && el('qRows').children.length===1);
  assert(el('qRows').children[0].children[5].textContent.includes('1 / 2'),
    'First queued order/SKU after clearing must preserve selection');
  await wait(() => window.qcTestState.scan_state.scanOrder==='SPXVN222B');
  scan('SPXFAIL');
  await wait(() => !el('qRun').disabled);
  scan('12_34');
  assert(el('qScanFeedback').textContent.includes('CHƯA CHỌN ĐƠN'),
    'Failed next order must not fall back to the only previous order');
  assert(el('qRows').children[0].children[5].textContent.includes('1 / 2'),
    'Failed lookup must preserve the previous count');
  // Exact full SKU from the reported screenshot; never guess a missing prefix.
  window.qcTestState.orders.SPXVN06307476402C = {
    task:'TASK-SCREENSHOT',asn:'RIVNDL123',scan_token:'screenshot',barcode_version:4,
    skus:{'24797375740_259000056706':{qty:1,name:'Screenshot regression',barcodes:[],images:[]}},
    entries:[{sku:'24797375740_259000056706',kind:'good',quality:'',qty:1}]
  };
  scan('SPXVN06307476402C');
  await wait(() => !el('qRun').disabled);
  const screenshotRow = () => document.querySelector('tr[data-awb="SPXVN06307476402C"]');
  scan('4797375740_259000056706');
  assert(el('qScanFeedback').textContent.includes('SAI SKU') && screenshotRow().children[5].textContent.includes('0 / 1'),
    'Missing initial 2 must never be guessed from SKU suffix');
  scan('24797375740_259000056706');
  assert(screenshotRow().children[5].textContent.includes('1 / 1'),
    'Complete screenshot SKU must match the selected order');
  return {passed:9};
};

window.runQcScanRegression = async function () {
  const el = id => document.getElementById(id);
  const wait = async predicate => {
    for (let i = 0; i < 100; i++) {
      if (predicate()) return;
      await new Promise(resolve => setTimeout(resolve, 10));
    }
    throw Error('UI did not settle');
  };
  const scan = async code => {
    el('qCode').value = code;
    el('qScan').requestSubmit();
    await wait(() => !el('qRun').disabled);
  };
  const assert = (condition, label) => { if (!condition) throw Error(label); };
  el('demMode').value = 'qc';
  el('demMode').dispatchEvent(new Event('change'));
  await wait(() => el('qRows').children.length === 1);
  await scan('SPXFAIL');
  await scan('12_34');
  assert(el('qScanFeedback').textContent.includes('CHƯA CHỌN ĐƠN'),
         'Failed order lookup must not reselect the only old order');
  assert(el('qRows').children[0].children[5].textContent.includes('0 / 2'),
         'Failed order must not increment old SKU');
  await scan('NEWCARRIER123');
  assert(window.qcTestCommands.includes('qc xem good VNDL NEWCARRIER123'),
         'Unknown carrier prefixes must reach order lookup');
  await scan('SPXOLD');
  await scan('12_34');
  assert(el('qRows').children[0].children[5].textContent.includes('1 / 2'),
         'Explicitly selected order accepts its SKU');
  el('qSite').value='VNDB';
  el('qSite').dispatchEvent(new Event('change'));
  await wait(() => !el('qRun').disabled);
  assert(el('qSite').value==='VNDL'&&!window.qcTestCommands.includes('qc xóa'),
         'Switching warehouse must not silently delete pending orders');
  const row = () => document.querySelector('tr[data-awb="SPXOLD"]');
  row().querySelector('.qEnough').click();
  await wait(() => Object.values(window.qcTestState.scan_state.checked).includes(2));
  assert(row().children[5].textContent.includes('2 / 2'), 'Enough persists the inspection');
  row().querySelector('.qDeleteOrder').click();
  await wait(() => !row() && !el('qRun').disabled);
  await scan('SPXOLD');
  assert(row().children[5].textContent.includes('0 / 2'), 'Deleted and re-added order starts unconfirmed');
  row().click();
  el('qEdit').requestSubmit();
  await wait(() => !el('qDialog').open && !el('qRun').disabled);
  await wait(() => Object.values(window.qcTestState.scan_state.checked).includes(2));
  assert(row().children[5].textContent.includes('2 / 2'), 'Save confirms the whole SKU quantity');
  await scan('ALIASORDER');
  window.qcTestResolve = () => ({status: 'matched', sku: '12_34'});
  let start = window.qcTestCommands.length;
  await scan('6977396930331');
  let aliasRow = () => document.querySelector('tr[data-awb="ALIASORDER"]');
  assert(aliasRow().children[5].textContent.includes('1 / 2'), 'Unknown UPC is resolved before counting');
  assert(window.qcTestCommands.slice(start).includes('qc mã ALIASORDER 6977396930331'), 'UPC resolution is scoped to selected order');
  start = window.qcTestCommands.length;
  await scan('6977396930331');
  assert(aliasRow().children[5].textContent.includes('2 / 2'), 'Resolved UPC counts next scan locally');
  assert(!window.qcTestCommands.slice(start).some(c => c.startsWith('qc mã ')), 'Cached UPC needs no network lookup');
  await scan('6977396930331');
  assert(el('qScanFeedback').textContent.includes('QUÉT DƯ'), 'Resolved UPC cannot overcount');
  await scan('SPXOLD');
  start = window.qcTestCommands.length;
  await scan('6977396930331');
  assert(window.qcTestCommands.slice(start).includes('qc mã SPXOLD 6977396930331'), 'Alias from another order must be resolved again');
  window.qcTestResolve = () => ({status: 'unmatched'});
  await scan('TEXTORDER');
  window.qcTestResolve = () => ({status: 'matched', sku: '12_34'});
  for(const code of ['VNH0060173-0', 'LA-DGPB-71139-CHESTNUTBROWN-1PCS']){
    start = window.qcTestCommands.length;
    await scan(code);
    assert(!window.qcTestCommands.slice(start).some(c => c.startsWith('qc xem ')), 'Text alias must not reach order lookup: '+code);
  }
  assert(document.querySelector('tr[data-awb="TEXTORDER"]').children[5].textContent.includes('2 / 2'), 'Both text aliases confirm the selected SKU');
  window.qcTestResolve = () => ({status: 'ambiguous'});
  await scan('8850029042237');
  assert(el('qScanFeedback').textContent.includes('MÃ KHỚP NHIỀU SKU'), 'Ambiguous UPC cannot count');
  window.qcTestResolve = () => ({status: 'unmatched'});
  await scan('9999999999999');
  assert(el('qScanFeedback').textContent.includes('CHƯA XÁC NHẬN MÃ'), 'Unresolved UPC is not claimed to be a verified mismatch');
  await scan('NEWCARRIER456');
  assert(window.qcTestCommands.includes('qc xem good VNDL NEWCARRIER456'), 'New carrier still works while an order is selected');
  let release;
  window.qcTestResolve = () => new Promise(resolve => {release=resolve;});
  el('qCode').value='8850029042237';el('qScan').requestSubmit();
  await wait(() => !!release);
  for(const code of ['QUEUEDORDER', '1234']){
    el('qCode').value=code;el('qScan').requestSubmit();
  }
  window.qcTestResolve = () => ({status: 'unmatched'});
  release({status: 'matched', sku: '12_34'});
  await wait(() => document.querySelector('tr[data-awb="QUEUEDORDER"]')?.children[5].textContent.includes('1 / 2'));
  assert(document.querySelector('tr[data-awb="NEWCARRIER456"]').children[5].textContent.includes('1 / 2'), 'Delayed resolution counts the original selected order');
  assert(document.querySelector('tr[data-awb="QUEUEDORDER"]').children[5].textContent.includes('1 / 2'), 'Queued order then SKU preserves scanner order');
  window.qcTestResolve = () => {throw Error('Offline timeout');};
  await scan('UNRECOGNIZED-CARRIER-123');
  await scan('12_34');
  assert(el('qScanFeedback').textContent.includes('CHƯA CHỌN ĐƠN'), 'Failed ambiguous text lookup must not retain old order');
  assert(document.querySelector('tr[data-awb="QUEUEDORDER"]').children[5].textContent.includes('1 / 2'), 'Following SKU cannot increment old order after failed lookup');
  return {passed: 24};
};
