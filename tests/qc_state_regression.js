// Run after qc-state.js in an isolated page. No WMS or real HTTP calls.
window.runQcStateRegression = async function () {
  const originalFetch = window.fetch;
  const assert = (condition, label) => { if (!condition) throw Error(label); };
  const tick = () => new Promise(resolve => setTimeout(resolve, 0));
  const input = qty => ({checked: {sku: qty}, good: 'RIB1', dame: '', scanOrder: 'AWB'});
  const draft = {id: 'one', site: 'VNDL', revision: 0, scan_state: {revision: 0}};
  try {
    const calls = [], accepted = [], errors = [];
    let release, serverRevision = 0, last;
    window.fetch = async (_url, options) => {
      const snapshot = JSON.parse(options.body).args[0];
      calls.push(snapshot);
      if (calls.length === 1) {
        last = snapshot;
        serverRevision = 1;
        await new Promise(resolve => { release = resolve; });
        throw Error('response lost after commit');
      }
      if (snapshot.scan_revision === serverRevision) {
        last = snapshot;
        serverRevision++;
      } else {
        assert(JSON.stringify(snapshot) === JSON.stringify(last), 'Replay must retain the exact unconfirmed snapshot');
      }
      return {ok: true, json: async () => ({ok: true, data: {qc_draft: {
        ...draft, revision: serverRevision, scan_state: {...snapshot, revision: serverRevision}
      }}})};
    };
    const store = new window.QcScanState({acceptDraft: value => accepted.push(value), onError: error => errors.push(error)});
    store.save(draft, input(1));
    store.save(draft, input(2));
    release();
    await tick();
    assert(errors.length > 0, 'A lost response must be surfaced');
    await store.flush();
    assert(calls.length === 3, 'Retry A before sending B');
    assert(calls[1].checked.sku === 1 && calls[1].scan_revision === 0, 'A is retried unchanged');
    assert(calls[2].checked.sku === 2 && calls[2].scan_revision === 1, 'B uses the acknowledged revision');
    assert(accepted.at(-1).scan_state.checked.sku === 2, 'Latest inspection is durable');
    assert(store.pending === null && store.unconfirmed === null, 'Run flush leaves no unsaved scan');

    let conflictMessage = '';
    window.fetch = async () => ({ok: true, json: async () => ({ok: false, code: 'qc_state_conflict', error: 'Conflict'})});
    const conflict = new window.QcScanState({acceptDraft: () => { throw Error('Cannot accept a rejected snapshot'); }, onError: error => {conflictMessage = error.message;}});
    conflict.save(draft, input(1));
    await tick();
    assert(conflictMessage.includes('Tải lại'), 'A real concurrent edit requires explicit reload');
    assert(conflict.revision === 0 && conflict.pending.checked.sku === 1, 'Conflict preserves local unsaved counts');
    let releaseBody;
    const delayedAccepted = [];
    window.fetch = async () => ({ok: true, json: () => new Promise(resolve => { releaseBody = resolve; })});
    const delayed = new window.QcScanState({acceptDraft: value => delayedAccepted.push(value), onError: error => { throw error; }});
    delayed.save(draft, input(1));
    await tick();
    const newerDraft = {id: 'two', site: 'VNDB', scan_state: {revision: 7}};
    delayed.attach(newerDraft);
    releaseBody({ok: true, data: {qc_draft: {...draft, scan_state: {revision: 1}}}});
    await delayed.flush();
    assert(delayed.draftId === 'two' && delayed.revision === 7, 'Old response body cannot reset the new draft revision');
    assert(delayedAccepted.length === 0, 'Old response body cannot replace the new view');
    assert(delayed.pending === null && delayed.unconfirmed === null, 'Old response body cannot resurrect old pending scans');
    return {passed: 11};
  } finally {
    window.fetch = originalFetch;
  }
};
