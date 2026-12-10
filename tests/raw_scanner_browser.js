(() => {
  const el = id => document.getElementById(id);
  const records = [], requests = [];
  let events = [], sequence = 0, lease = {}, learning = true, paired = false;
  let fakeCandidate = null, failPoll = false, polls = 0, slowBF = null;
  let activeBF = 0, maxBF = 0;
  // The integrated test tab does not own OS focus. Simulate that gate only here.
  let desktopFocus = true;
  document.hasFocus = () => desktopFocus;
  for (const [form,id] of [['qScan','qCode'],['arrScan','arrCode']]) {
    el(form).onsubmit = event => {
      event.preventDefault(); records.push([id,el(id).value]); el(id).value = '';
    };
  }
  window.makeScan = async code => {
    maxBF = Math.max(maxBF, ++activeBF);
    if (slowBF) await slowBF;
    records.push(['scanInput',code]); activeBF--; el('scanInput').value = '';
  };
  window.fetch = async (url, options) => {
    if (url !== '/desktop/api/raw_scanner') throw Error('Unexpected request '+url);
    const [action,payload] = JSON.parse(options.body).args;
    requests.push(action);
    if (action === 'poll') {
      polls++;
      if (failPoll) throw Error('offline');
      lease = payload;
      events = events.filter(x => x.id > payload.ack);
    }
    if (action === 'start') lease = payload;
    if (action === 'confirm') { learning = false; paired = true; fakeCandidate = null; }
    return {ok:true,json:async () => ({ok:true,learning,paired,candidate:fakeCandidate,
      events:events.map(x => ({...x})),message:learning?'Quét cùng mã hai lần':'Máy quét sẵn sàng'})};
  };
  window.runRawScannerRegression = async () => {
    let passed = 0;
    const assert = (value, text) => { if (!value) throw Error(text); passed++; };
    const pause = ms => new Promise(resolve => setTimeout(resolve,ms));
    const wait = async fn => {
      for (let i=0;i<150;i++) { if (fn()) return; await pause(20); }
      throw Error('Timeout');
    };
    const button = id => el(id).parentNode.querySelector('[data-raw-scanner]');
    const focus = async id => {
      const previous = polls;
      el(id).focus(); await wait(() => polls > previous && lease.target === id);
    };
    const emit = (code, extra={}) => {
      const event = {id:++sequence,target:lease.target,epoch:lease.epoch,code,...extra};
      events.push(event); return event;
    };
    try {
      assert(!el('qCode').readOnly,'Normal mode must remain editable');
      button('qCode').click();
      await wait(() => requests.includes('start'));
      assert(['qCode','arrCode','scanInput'].every(id=>el(id).readOnly),'Protect all scan fields');
      assert(!el('remark').readOnly,'Vietnamese remarks remain editable');
      await focus('qCode');
      emit('SPXPAIR'); await pause(250);
      assert(records.length===0,'Pairing samples must not enter workflows');
      fakeCandidate = {code:'SPXPAIR',count:2};
      const confirm = el('qCode').parentNode.querySelectorAll('[data-raw-scanner]')[1];
      await wait(() => !confirm.hidden); confirm.click();
      await wait(() => requests.includes('confirm'));
      await focus('qCode');
      const before = records.length;
      el('qCode').value = 'SPXĐÃBỊSỬA';
      const key = new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true});
      el('qCode').dispatchEvent(key);
      el('qScan').requestSubmit();
      assert(key.defaultPrevented && records.length===before,'Legacy Enter/submit blocked');
      const composition = new InputEvent('beforeinput',{inputType:'insertCompositionText',data:'đ',bubbles:true,cancelable:true});
      el('qCode').dispatchEvent(composition);
      assert(composition.defaultPrevented,'IME insertion blocked in scan fields');
      const remarkInput = new InputEvent('beforeinput',{inputType:'insertText',data:'đ',bubbles:true,cancelable:true});
      el('remark').dispatchEvent(remarkInput);
      assert(!remarkInput.defaultPrevented,'Vietnamese remark input untouched');
      const event = emit('24797375740_259000056706');
      await wait(() => records.length===before+1);
      assert(records.at(-1)[1]===event.code,'QC receives exact raw code, not edited text');
      events.push(event); await pause(250);
      assert(records.length===before+1,'Repeated event ID not counted again');
      emit('24797375740_259000056706');
      await wait(() => records.length===before+2);
      assert(records.length===before+2,'Two physical scans of same code both accepted');
      el('arrivingDialog').showModal();
      await focus('arrCode'); emit('SPXARRIVING');
      await wait(() => records.at(-1)[1]==='SPXARRIVING');
      assert(records.at(-1)[0]==='arrCode','Arriving uses its existing form');
      emit('WRONGTARGET',{target:'qCode'}); await pause(250);
      assert(!records.some(x=>x[1]==='WRONGTARGET'),'No cross-target delivery');
      el('arrivingDialog').close();
      await focus('scanInput'); emit('6977396930331');
      await wait(() => records.at(-1)[1]==='6977396930331');
      assert(records.at(-1)[0]==='scanInput','DEM BF uses makeScan');
      const oldEpoch = lease.epoch;
      el('remark').focus(); await pause(150); await focus('scanInput');
      emit('STALE',{epoch:oldEpoch}); await pause(250);
      assert(!records.some(x=>x[1]==='STALE'),'Focus generation rejects stale frames');
      emit('ĐÃBIẾNDẠNG'); await pause(250);
      assert(!records.some(x=>x[1]==='ĐÃBIẾNDẠNG'),'Never remove accents or guess codes');
      let release;
      slowBF = new Promise(resolve => {release=resolve;});
      emit('BF1'); emit('BF2');
      await wait(() => activeBF===1);
      const count = polls; await pause(350);
      assert(polls>count+1,'Renew capture lease while BF lookup is slow');
      slowBF = null; release();
      await wait(() => records.at(-1)[1]==='BF2');
      assert(maxBF===1,'BF submissions serialized');
      desktopFocus=false; emit('OTHERAPP'); await pause(250);
      assert(!records.some(x=>x[1]==='OTHERAPP'),'Background page cannot consume scans');
      desktopFocus=true;
      failPoll=true; await pause(250);
      assert(el('scanInput').readOnly,'Network failure never silently enables legacy input');
      failPoll=false;
      button('scanInput').click(); await wait(() => !el('scanInput').readOnly);
      assert(!el('qCode').readOnly&&!el('arrCode').readOnly,'Stop restores manual fields');
      el('qCode').value='MANUAL'; el('qScan').requestSubmit();
      assert(records.at(-1)[1]==='MANUAL','Manual submit works after stop');
      el('result').textContent=`PASS: ${passed} checks`;
      el('result').dataset.status='passed';
    } catch (error) {
      el('result').textContent=`FAIL after ${passed}: ${error.message}`;
      el('result').dataset.status='failed';
    }
  };
})();
