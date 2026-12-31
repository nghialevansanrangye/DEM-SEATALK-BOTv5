(() => {
  const root=document.createElement('section'); root.id='nativeQc'; root.hidden=true;
  root.innerHTML=`<div class="ribbon"><form class="scan-row" id="qScan"><label>Vận đơn</label><input id="qCode" placeholder="Quét vận đơn / ASN hoặc SKU rồi Enter" autocomplete="off"><button class="btn primary">Quét mã</button></form><select id="qSite"><option>VNDL</option><option>VNDB</option></select><input id="qGood" placeholder="Rổ Good RIB…"><input id="qDame" placeholder="Rổ Dame RIB…"><input id="qBackup" placeholder="Rổ phụ RIB…" title="Rổ phụ dự phòng khi rổ chính báo lỗi đầy/đóng"><button id="qRun" class="btn primary">Run QC</button><button id="qStop" class="btn outline" disabled>Dừng chạy</button><button id="qClear" class="btn outline" title="Xóa tất cả đơn đã chạy và chưa chạy khỏi bảng">Xóa tất cả</button></div>
  <div class="inventory-summary"><strong id="qCount">0 đơn</strong><span>QC → Judging → Receiving</span><span id="qStatus" role="status">Good mặc định · Click dòng để sửa</span></div>
  <div class="review-table-toolbar"><h2>Danh sách QC</h2><input id="qSearch" placeholder="Tìm vận đơn / SKU"></div><div class="qTable"><table><thead><tr><th>STT</th><th>Vận đơn</th><th>SKU</th><th>Sản phẩm</th><th>SL WMS</th><th>Đã kiểm</th><th>Good / Dame</th><th>Trạng thái</th><th aria-label="Xóa đơn"></th></tr></thead><tbody id="qRows"></tbody></table><div class="qEmpty">Quét vận đơn để bắt đầu · Good mặc định · Chọn dòng để sửa Good / Dame</div></div>
  <div class="ribbon" hidden><span>Sau khi đóng rổ Dame:</span><select id="qPeriod"><option>7 ngày</option><option selected>30 ngày</option><option>3 tháng</option></select><button id="qSheet" class="btn outline">Cập nhật Sheet</button><button id="qRack" class="btn primary">Rack Dame</button></div>
  <dialog id="qDialog"><form id="qEdit"><div class="editor-head"><h2>Sửa SKU QC</h2><button id="qClose" type="button" class="icon-button">×</button></div><p id="qItem"></p><div id="qImages" aria-label="Ảnh sản phẩm"></div><div class="qFields"><label>Good<input id="qGoodQty" type="number" min="0" step="1"></label><label>Dame<input id="qDameQty" type="number" min="0" step="1"></label></div><div id="qDamage"><div class="qFields"><label>Lỗi<select id="qCause"><option value="wh">WH</option><option value="3pl">3PL</option></select></label><label>Mức hư hỏng<select id="qDegree"><option value="10">1 - Minor (1%-10%)</option><option value="20">2 - Minor (11%-20%)</option><option value="30">3 - Moderate (21%-30%)</option><option value="40">4 - Moderate (31%-40%)</option><option value="50">5 - Major (41%-50%)</option><option value="60">6 - Major (51%-60%)</option><option value="70">7 - Severe (61%-70%)</option><option value="80">8 - Severe (71%-80%)</option><option value="90">9 - Critical (81%-90%)</option><option value="100">10 - Critical (91%-100%)</option></select></label></div><label>Remark QC<input id="qNote" maxlength="150"></label><label>Remark Judging<input id="qJudge" maxlength="150"></label></div><p id="qError" role="status"></p><div class="qActions"><button class="btn primary">Lưu</button></div></form></dialog><div id="qContext" role="menu" hidden><button type="button" id="qCopy" role="menuitem">Copy mã đơn</button><button type="button" id="qCopySku" role="menuitem">Copy SKU</button></div>`;
  document.querySelector('.main').append(root);
  const speed=document.createElement('select');speed.id='qSpeed';speed.setAttribute('aria-label','Số đơn QC đồng thời');
  for(const [value,label] of [['1','Thường · 1 đơn'],['3','Turbo · 3 đơn'],['5','Turbo · 5 đơn']]){const option=document.createElement('option');option.value=value;option.textContent=label;speed.append(option);}
  speed.value='5';
  root.querySelector('#qRun').before(speed);
  const selectedLabel=document.createElement('span');selectedLabel.id='qSelectedOrder';
  selectedLabel.setAttribute('role','status');root.querySelector('.inventory-summary').append(selectedLabel);
  root.querySelector('.inventory-summary span').textContent='Arriving nếu cần → QC → Judging → Receiving';
  const el=id=>root.querySelector('#'+id); let draft=null,busy=false,current=null;
  const judgeSelect=document.createElement('select');judgeSelect.id='qJudge';
  for(const label of ['','WH ĐÓNG SAI SOP','WH ĐÓNG ĐÚNG SOP']){
    const option=document.createElement('option');option.value=label;option.textContent=label||'Chọn kết quả SOP';judgeSelect.append(option);
  }
  el('qJudge').replaceWith(judgeSelect);
  el('qNote').autocomplete='off';
  const syncButton=document.createElement('button');syncButton.id='qSyncWms';syncButton.type='button';syncButton.className='btn outline';syncButton.textContent='Đồng bộ WMS';
  el('qDialog').querySelector('.qActions').prepend(syncButton);
  syncButton.onclick=()=>{if(!current||orderRunning(current.awb))return;const {awb,sku}=current;act(async()=>{
    await command(`qc xem ${draft.site} ${awb}`);
    el('qError').textContent='Đã đối chiếu WMS. SKU đã Remove hoàn toàn và chưa qua bước sau có thể sửa rồi Lưu.';
    return 'Đã đồng bộ WMS · '+awb;
  });};
  const checked=new Map();let scanOrder=null,selectionBlocked=false;
  let restoredDraft=null;
  const scanStore = new window.QcScanState({
    acceptDraft,
    onError: error => { el('qStatus').textContent = error.message + ' Đã giữ số lượng trên màn hình; chưa chạy QC khi chưa lưu được.'; }
  });
  function restoreScanState(){
    if(!draft?.id||restoredDraft===draft.id)return;
    restoredDraft=draft.id;checked.clear();scanOrder=null;
    scanStore.attach(draft);
    let saved=draft.scan_state;
    if(!saved){
      // One-time migration for an already open, pre-upgrade browser origin.
      try{
        const legacy=JSON.parse(localStorage.getItem('dem-qc-scan:'+draft.id)||'null');
        if(legacy?.site===draft.site)saved=legacy;
      }catch(_){}
    }
    saved=saved||{};
    for(const [awb,o] of Object.entries(draft.orders||{}))for(const [sku,info] of Object.entries(o.skus)){
      const key=checkKey(awb,sku),qty=saved.checked?.[key];
      if(Number.isSafeInteger(qty)&&qty>=0&&qty<=info.qty)checked.set(key,qty);
    }
    el('qGood').value=typeof saved.good==='string'?saved.good:(draft.baskets?.[0]||'');
    el('qDame').value=typeof saved.dame==='string'?saved.dame:(draft.baskets?.[1]||'');
    el('qBackup').value=typeof saved.backup==='string'?saved.backup:(draft.baskets?.[2]||'');
    scanOrder=draft.orders[saved.scanOrder]?saved.scanOrder:null;
    if(!draft.scan_state)saveScanState();
  }
  function saveScanState(){
    if(!draft?.id)return;
    const valid=new Set(Object.entries(draft.orders).flatMap(([awb,o])=>Object.keys(o.skus).map(sku=>checkKey(awb,sku))));
    for(const key of checked.keys())if(!valid.has(key))checked.delete(key);
    if(!draft.orders[scanOrder])scanOrder=null;
    const state={checked:Object.fromEntries(checked),good:el('qGood').value.trim().toUpperCase(),
      dame:el('qDame').value.trim().toUpperCase(),backup:el('qBackup').value.trim().toUpperCase(),scanOrder};
    scanStore.save(draft,state);
  }
  for(const id of ['qGood','qDame','qBackup'])el(id).addEventListener('input',saveScanState);
  let runningQc=false,pendingScanRow=null;
  const runOrders=new Set();
  const orderRunning=awb=>runOrders.has(awb)||(draft?.running_orders||[]).includes(awb);
  function acceptDraft(value){
    if(value&&draft&&value.id===draft.id&&(value.revision||0)<(draft.revision||0))return;
    draft=value;
  }
  function syncControls(){
    const batchActive=runningQc||(draft?.running_orders||[]).length>0;
    selectedLabel.textContent=scanOrder&&draft?.orders?.[scanOrder]?'Đơn đang chọn: '+scanOrder:'Chưa chọn đơn';
    if(!runningQc)el('qRun').textContent=draft?.state==='paused'?'Chạy tiếp đơn chưa xong':'Run QC';
    root.querySelectorAll('input,button,select').forEach(n=>{
      n.disabled=(busy&&!['qCode','qCopy','qCopySku','qSearch','qArriving'].includes(n.id))||
        (batchActive&&['qRun','qSite','qClear','qGood','qDame','qSpeed','qSheet','qRack'].includes(n.id));
      if((n.classList.contains('qDeleteOrder')||n.classList.contains('qEnough'))&&orderRunning(n.closest('tr')?.dataset.awb))n.disabled=true;
    });
    el('qStop').disabled=!batchActive;
  }
  async function clearReceivedOrders(){
    if(runningQc)return;
    let count=0;
    for(const [awb,o] of Object.entries(draft?.orders||{})){
      if(o.done!==true||o.error)continue;
      const keys=Object.keys(o.skus).map(sku=>checkKey(awb,sku));
      await executeCommand('qc bỏ '+awb);
      for(const key of keys)checked.delete(key);
      if(scanOrder===awb)scanOrder=null;
      if(current?.awb===awb)current=null;
      count++;
    }
    if(count){saveScanState();el('qStatus').textContent+=' · Đã dọn '+count+' đơn Receiving thành công.';}
  }
  function revealRow(awb,sku){
    const box=root.querySelector('.qTable');
    const row=Array.from(el('qRows').children).find(r=>r.dataset.awb===awb&&(!sku||r.dataset.sku===sku));
    if(!row)return;
    if(row.hidden){el('qSearch').value='';filter();}
    const bounds=box.getBoundingClientRect(),rect=row.getBoundingClientRect();
    const header=box.querySelector('thead').getBoundingClientRect().height;
    if(rect.top<bounds.top+header)box.scrollTop+=rect.top-bounds.top-header-2;
    else if(rect.bottom>bounds.bottom)box.scrollTop+=rect.bottom-bounds.bottom+2;
  }
  async function command(text, selected=null){
    if(!text.startsWith('qc chạy '))return executeCommand(text);
    if(speed.value!=='1')text+=' turbo '+speed.value;
    if(selected)text+=' orders '+selected.join(',');
    runningQc=true;runOrders.clear();for(const [awb,o] of Object.entries(draft?.orders||{}))if(!o.done&&(!selected||selected.includes(awb)))runOrders.add(awb);syncControls();el('qRun').textContent='Đang chạy…';focusScanner();
    let live=true,polling=false;
    const timer=setInterval(async()=>{
      if(polling)return;polling=true;
      try{
        const response=await fetch('/desktop/api/execute',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({args:['qc danh sách']})});
        const result=await response.json();
        if(live&&result.ok!==false&&result.data){acceptDraft(result.data.qc_draft);render();syncControls();}
      }catch(_){}finally{polling=false;}
    },700);
    try{return await executeCommand(text);}finally{live=false;clearInterval(timer);runningQc=false;runOrders.clear();syncControls();el('qRun').textContent='Run QC';}
  }
  el('qStop').onclick=async()=>{pauseAuto();el('qStop').disabled=true;try{const r=await executeCommand('qc dừng');el('qStatus').textContent=r.message;}catch(e){el('qStatus').textContent=e.message;el('qStop').disabled=!runningQc;}};
  const scanQueue=[];
  function focusScanner(){if(!root.hidden&&!el('qDialog').open&&el('qContext').hidden)el('qCode').focus({preventScroll:true});}
  function drainScans(){if(!busy&&!el('qDialog').open&&scanQueue.length){const item=scanQueue.shift();processScan(item.code);if(!busy)queueMicrotask(drainScans);}}
  el('qScan').onsubmit=e=>{e.preventDefault();const code=el('qCode').value.trim().toUpperCase();el('qCode').value='';focusScanner();if(code){scanQueue.push({code});if(busy)el('qStatus').textContent='Đã nhận '+code+' · '+scanQueue.length+' mã đang chờ · Có thể scan tiếp.';drainScans();}};
  el('qCode').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();el('qScan').requestSubmit();}});
  el('qDialog').addEventListener('close',()=>{focusScanner();drainScans();});
  root.addEventListener('click',e=>{if(!e.target.closest('input,select,textarea,button,dialog,[role="menu"],tr'))focusScanner();});
  window.addEventListener('focus',()=>{if(!document.activeElement?.matches('input:not(#qCode),textarea,select'))focusScanner();});
  const checkKey=(awb,sku)=>{const order=draft?.orders[awb];const parts=[draft?.id,draft?.site,order?.inspection_task||order?.task,awb,sku];if(order?.scan_token)parts.push(order.scan_token);return parts.join('|');};
  const checkedQty=(awb,sku)=>{
    const order=draft?.orders?.[awb];
    if(!order?.local_edit&&order?.completed_stages?.includes('qc'))return order.skus?.[sku]?.qty||0;
    return checked.get(checkKey(awb,sku))||0;
  };
  const scanFeedback=document.createElement('div');scanFeedback.id='qScanFeedback';scanFeedback.hidden=true;scanFeedback.setAttribute('role','status');scanFeedback.setAttribute('aria-live','polite');root.children[0].after(scanFeedback);
  function showScanFeedback(ok,text){selectedLabel.textContent=scanOrder?'Đơn đang chọn: '+scanOrder:'Chưa chọn đơn';text='Kho '+el('qSite').value+' · '+text;el('qStatus').textContent=text;el('qStatus').style.color=ok?'#14532d':'#991b1b';scanFeedback.hidden=false;scanFeedback.className=ok?'qScanCorrect':'qScanWrong';scanFeedback.textContent=(ok?'✓ ':'✕ ')+text;el('qCode').classList.toggle('qInputCorrect',ok);el('qCode').classList.toggle('qInputWrong',!ok);}
  function skuImage(info, large) {
    const box=document.createElement('span');box.className=large?'qPhoto qPhotoLarge':'qPhoto';
    const url=(info.images||[]).find(value=>typeof value==='string'&&value.startsWith('https://'));
    const fallback=()=>{box.textContent='Chưa có ảnh';box.classList.add('qNoPhoto');};
    if(!url){fallback();return box;}
    const img=document.createElement('img');img.alt=info.name||'Ảnh SKU';img.loading='lazy';img.referrerPolicy='no-referrer';img.src=url;img.onerror=fallback;box.append(img);return box;
  }
  async function executeCommand(text){if(!['qc danh sách','qc dừng'].includes(text))await scanStore.flush();const r=await fetch('/desktop/api/execute',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({args:[text]})});if(!r.ok)throw new Error('HTTP '+r.status);const result=await r.json();if(result.ok===false)throw new Error(result.message||result.error);if(result.data&&Object.hasOwn(result.data,'qc_draft'))acceptDraft(result.data.qc_draft);return result;}
  function filter(){for(const row of el('qRows').children)row.hidden=!row.textContent.toLowerCase().includes(el('qSearch').value.toLowerCase());}
  function orderStatus(order){
    const stages=order.completed_stages||[];
    const completed=order.done||stages.includes('receiving')?'Đã Receiving':
      stages.includes('judge')?'Đã Judging':stages.includes('qc')?'Đã QC':
      order.arrival_completed?'Đã Arriving':'';
    if(order.error)return (completed?completed+' · ':'')+'Lỗi: '+order.error;
    if(draft?.state==='paused'&&!order.done)return (completed?completed+' · ':'')+'Đã dừng';
    return completed||'Chờ chạy';
  }
  function render(){restoreScanState();const box=root.querySelector('.qTable'),top=box.scrollTop,left=box.scrollLeft;el('qRows').replaceChildren();Object.entries(draft?.orders||{}).filter(([,o])=>!o.done).forEach(([awb,o],index)=>Object.entries(o.skus).forEach(([sku,info])=>{const row=document.createElement('tr');row.tabIndex=0;row.dataset.awb=awb;row.dataset.sku=sku;const entries=o.entries.filter(e=>e.sku===sku);[index+1,awb,sku,info.name,info.qty,(checkedQty(awb,sku)===info.qty?"✓ ":"✕ ")+checkedQty(awb,sku)+" / "+info.qty,entries.map(e=>e.kind.toUpperCase()+': '+e.qty).join(' / ')||'Chưa khai báo',orderStatus(o)].forEach(v=>{const cell=document.createElement('td');cell.textContent=v;row.append(cell);});row.children[3].prepend(skuImage(info, false));row.children[5].style.color=checkedQty(awb,sku)===info.qty?"#15803d":"#b42332";row.children[5].style.fontWeight="700";addEnoughButton(row,awb,sku,info);addDelete(row,awb);row.onclick=()=>{closeMenu();edit(awb,sku);};row.onkeydown=e=>{if(e.key==='Enter'&&e.target===row)edit(awb,sku);};row.className=o.error?'qError':(o.done||checkedQty(awb,sku)===info.qty)?'qDone':'';el('qRows').append(row);}));el('qCount').textContent=Object.values(draft?.orders||{}).filter(o=>!o.done).length+' đơn';if(draft)el('qSite').value=draft.site;filter();box.scrollTop=top;box.scrollLeft=left;for(const cell of el('qRows').querySelectorAll('td'))cell.title=cell.textContent;if(pendingScanRow){revealRow(pendingScanRow.awb,pendingScanRow.sku);pendingScanRow=null;}}
  async function act(fn){if(busy)return;busy=true;syncControls();el('qStatus').textContent='Đang xử lý…';try{el('qStatus').textContent=await fn()||'Đã lưu.';}catch(e){el('qStatus').textContent=e.message;el('qError').textContent=e.message;try{await command('qc danh sách');}catch(_){}}finally{try{await clearReceivedOrders();}catch(error){el('qStatus').textContent+=' · Chưa dọn được đơn thành công: '+error.message;}busy=false;render();syncControls();focusScanner();drainScans();}}
  function damage(){const yes=Number(el('qDameQty').value)>0;el('qDamage').hidden=!yes;el('qNote').required=yes;el('qJudge').required=yes;}
  function edit(awb,sku){if(busy)return;if(orderRunning(awb)){el('qStatus').textContent='Đơn đang chạy; bạn có thể sửa đơn chờ lượt sau.';return;}scanOrder=awb;saveScanState();current={awb,sku};const o=draft.orders[awb],entries=o.entries.filter(e=>e.sku===sku),d=entries.find(e=>e.quality);el('qItem').textContent=awb+' · '+sku+'\n'+o.skus[sku].name;el('qImages').replaceChildren(...(o.skus[sku].images?.length ? o.skus[sku].images.map(url=>skuImage({...o.skus[sku],images:[url]},true)) : [skuImage(o.skus[sku],true)]));el('qGoodQty').value=entries.filter(e=>!e.quality).reduce((n,e)=>n+e.qty,0)||'';el('qDameQty').value=entries.filter(e=>e.quality).reduce((n,e)=>n+e.qty,0)||'';el('qCause').value=d?.kind||'wh';el('qDegree').value=String((d?.damage_degree||10)*10);el('qNote').value=d?.qc_note||'';el('qJudge').value=d?.judge_note||'';el('qError').textContent='';for(const id of ['qGoodQty','qDameQty'])el(id).max=o.skus[sku].qty;damage();el('qDialog').showModal();}
  for(const [field,other] of [['qDameQty','qGoodQty'],['qGoodQty','qDameQty']])el(field).oninput=()=>{
    const total=draft.orders[current.awb].skus[current.sku].qty,input=el(field),raw=Number(input.value);
    const value=Math.min(total,Math.max(0,Number.isFinite(raw)?Math.trunc(raw):0));
    input.value=value||'';el(other).value=total-value||'';
    el('qError').textContent=raw!==value?'Số lượng phải là số nguyên từ 0 đến '+total+'. Đã điều chỉnh về '+value+'.':'';
    damage();
  };
  el('qClose').onclick=()=>el('qDialog').close();el('qSearch').oninput=filter;
  el('qCode').addEventListener('input',()=>{el('qStatus').style.color='';});
  let copyTarget=null;
  function closeMenu(){el('qContext').hidden=true;}
  function addEnoughButton(row,awb,sku,info){
    const dates=document.createElement('div');dates.className='qSkuDates';
    const dateText=value=>{if(!value)return 'Chưa có';const date=new Date(value*1000);return Number.isNaN(date.getTime())?'Không hợp lệ':date.toLocaleDateString('en-GB',{timeZone:'Asia/Ho_Chi_Minh'});};
    const start=info.production_date,end=info.expiration_date;
    const lifecycle=Number.isInteger(info.lifecycle)&&info.lifecycle>=0?info.lifecycle+' ngày':'Chưa có';
    for(const label of ['NSX: '+dateText(start),'HSD: '+dateText(end),'Lifecycle QC: '+lifecycle]){const line=document.createElement('div');line.textContent=label;dates.append(line);}
    row.cells[3].append(dates);
    if(checkedQty(awb,sku)===info.qty)return;
    const button=document.createElement('button');
    button.type='button';button.className='btn qEnough';button.textContent='Đủ';
    button.style.marginLeft='8px';
    button.title='Xác nhận đã kiểm đủ '+info.qty+' sản phẩm của SKU '+sku;
    button.disabled=busy||orderRunning(awb);
    button.onclick=e=>{
      e.stopPropagation();
      if(busy||orderRunning(awb))return;
      checked.set(checkKey(awb,sku),info.qty);
      pendingScanRow={awb,sku};
      saveScanState();render();syncControls();focusScanner();
      el('qStatus').textContent='Đã xác nhận đủ SKU '+sku+' · '+info.qty+'/'+info.qty+'.';
    };
    row.children[5].append(button);
  }
  function addDelete(row,awb){
    const cell=document.createElement('td'),button=document.createElement('button');
    button.type='button';button.className='qDeleteOrder';button.textContent='×';
    button.disabled=orderRunning(awb);
    button.title='Xóa toàn bộ đơn '+awb;button.setAttribute('aria-label',button.title);
    button.onclick=e=>{e.stopPropagation();closeMenu();act(async()=>{await command('qc bỏ '+awb);saveScanState();if(current?.awb===awb)current=null;return 'Đã xóa đơn '+awb+' khỏi bảng.';});};
    cell.append(button);row.append(cell);
  }
  el('qRows').addEventListener('contextmenu',e=>{const row=e.target.closest('tr');if(!row)return;e.preventDefault();copyTarget={awb:row.dataset.awb,sku:row.dataset.sku};const menu=el('qContext');menu.hidden=false;menu.style.left=Math.max(0,Math.min(e.clientX,window.innerWidth-menu.offsetWidth-8))+'px';menu.style.top=Math.max(0,Math.min(e.clientY,window.innerHeight-menu.offsetHeight-8))+'px';el('qCopy').focus();});
  document.addEventListener('pointerdown',e=>{if(!el('qContext').contains(e.target))closeMenu();});
  document.addEventListener('keydown',e=>{if(e.key==='Escape')closeMenu();});
  window.addEventListener('resize',closeMenu);document.addEventListener('scroll',closeMenu,true);
  for(const id of ['qGoodQty','qDameQty'])el(id).addEventListener('focus',()=>el(id).select());
  async function lookupScannedOrder(code, fallbackOrder = null){
    selectionBlocked=true;
    try{await command(`qc xem good ${el('qSite').value} ${code}`);}
    catch(error){
      scanOrder=fallbackOrder&&draft?.orders?.[fallbackOrder]?fallbackOrder:null;
      selectionBlocked=!scanOrder;
      saveScanState();
      showScanFeedback(false,scanOrder
        ?'SAI MÃ · '+code+' không thuộc đơn '+scanOrder+' · Quét lại đúng SKU/UPC của đơn '+scanOrder+'.'
        :'CHƯA XÁC ĐỊNH MÃ · '+code+' · Không xác nhận được SKU hoặc vận đơn. '+error.message);
      throw error;
    }
    // Initialize a new draft before selecting the scanned order. Otherwise the
    // first render restores its older scan_state while this selection is saving.
    restoreScanState();
    scanOrder=draft.orders[code]?code:Object.keys(draft.orders).find(awb=>draft.orders[awb].asn===code);
    if(!scanOrder)throw new Error('Không xác định được đơn vừa quét trong danh sách.');
    selectionBlocked=false;current={awb:scanOrder};pendingScanRow={awb:scanOrder};saveScanState();
    await scanStore.flush();
    showScanFeedback(true,'Đã chọn đơn '+scanOrder+' · Quét SKU của đơn này.');
    return 'Đơn '+code+' · Quét từng SKU để kiểm hàng trước khi QC.';
  }
  function processScan(code){
    const orders=draft?.orders||{};
    scanFeedback.hidden=true;el('qCode').classList.remove('qInputCorrect','qInputWrong');
    const active=orders[scanOrder];
    const candidates=Object.entries(active?.skus||{});
    const exact=candidates.filter(([sku,info])=>sku===code||(info.barcodes||[]).includes(code));
    const matches=exact.length?exact:candidates.filter(([sku])=>sku.split('_').includes(code));
    const knownOrder=Object.keys(orders).find(key=>key===code||orders[key].asn===code);
    // Recognized full tracking/ASN shapes go straight to order lookup. Other
    // carriers remain supported by the fallback below; this is not an allowlist.
    const explicitOrder=/^(SPXVN[0-9]+[A-Z]|RI(VNDL|VNDB)[0-9]+)$/.test(code);
    const activeComplete=candidates.length>0&&candidates.every(([sku,info])=>checkedQty(scanOrder,sku)===info.qty);
    // Manual Save/Enough and barcode scans must use the same order boundary.
    // Keep recognized SKU scans on the old order so excess scans stay blocked.
    if(activeComplete&&!knownOrder&&!matches.length&&!/^\d+_\d+$/.test(code)&&
       /^[A-Z0-9][A-Z0-9_-]{0,79}$/.test(code)){
      act(()=>lookupScannedOrder(code,scanOrder));return;
    }
    // Unknown aliases are resolved only against the selected order's QC task.
    // A cache hit stays local; no catalog or other-order lookup is performed.
    if(!knownOrder&&!explicitOrder&&!matches.length&&active&&!orderRunning(scanOrder)&&
       !/^\d+_\d+$/.test(code)&&/^[A-Z0-9][A-Z0-9_.\-/]{0,199}$/.test(code)){
      const awb=scanOrder,identity=checkKey(awb,'');
      act(async()=>{
        let result;
        try{result=await command(`qc mã ${awb} ${code}`);}
        catch(error){
          showScanFeedback(false,'CHƯA ĐỐI CHIẾU ĐƯỢC MÃ · '+code+' · Đơn '+awb+' · Quét lại đúng SKU/UPC. '+error.message);throw error;
        }
        if(scanOrder!==awb||checkKey(awb,'')!==identity)throw new Error('Đơn đang chọn đã thay đổi; quét lại mã hàng.');
        const resolved=result.data?.qc_resolution;
        if(resolved?.awb!==awb||resolved?.code!==code)throw new Error('Phản hồi đối chiếu không khớp mã đang quét.');
        if(resolved.status==='matched'){
          if(!draft?.orders?.[awb]?.skus?.[resolved.sku])throw new Error('SKU trả về không thuộc đơn đang chọn.');
          processScan(resolved.sku);
          return el('qStatus').textContent;
        }
        if(resolved.status==='ambiguous'){
          showScanFeedback(false,'MÃ KHỚP NHIỀU SKU · Quét đầy đủ SKU để xác định đúng sản phẩm.');
          return el('qStatus').textContent;
        }
        if(resolved.status==='unavailable'){
          showScanFeedback(false,resolved.message||'Chưa xác minh được UPC. Quét mã SKU trong đơn Return để tiếp tục.');
          return el('qStatus').textContent;
        }
        if(resolved.status!=='unmatched')throw new Error('WMS chưa xác nhận kết quả đối chiếu mã.');
        // Preserve arbitrary carrier support, but only after testing the SKU alias.
        if(!/^\d+$/.test(code)&&/^[A-Z0-9][A-Z0-9_-]{0,79}$/.test(code))return lookupScannedOrder(code, awb);
        showScanFeedback(false,'CHƯA XÁC NHẬN MÃ · '+code+' với SKU của đơn '+awb+' · Không cộng số lượng.');
        return el('qStatus').textContent;
      });
      return;
    }
    // Explicit order selection wins; never infer a carrier from a fixed prefix list.
    if(!knownOrder&&(matches.length||/^\d+_\d+$/.test(code)||/^\d+$/.test(code))){
      if(matches.length>1){showScanFeedback(false,'MÃ KHỚP NHIỀU SKU · Quét đầy đủ SKU để xác định đúng sản phẩm.');return;}
      if(matches.length===1)code=matches[0][0];
      let awb=orders[scanOrder]?scanOrder:null;
      if(!awb){showScanFeedback(false,'CHƯA CHỌN ĐƠN · Quét mã đơn trước khi kiểm SKU.');return;}
      if(orderRunning(awb)){showScanFeedback(false,'Đơn đang chạy · Quét vận đơn mới để chuẩn bị lượt sau.');return;}if(!orders[awb].skus[code]){showScanFeedback(false,'SAI SKU · '+code+' không thuộc đơn '+awb+' · Không cộng số lượng.');focusScanner();return;}
      const qty=checkedQty(awb,code),expected=orders[awb].skus[code].qty;
      if(qty>=expected){showScanFeedback(false,'QUÉT DƯ · SKU '+code+' thuộc đơn '+awb+' nhưng đã đủ '+qty+'/'+expected+' · Không cộng thêm.');focusScanner();return;}
      checked.set(checkKey(awb,code),qty+1);scanOrder=awb;pendingScanRow={awb,sku:code};
      showScanFeedback(true,'ĐÚNG SKU · '+code+' · Đơn '+awb+' · Đã kiểm '+(qty+1)+'/'+expected);
      const complete=Object.entries(orders[awb].skus).every(([sku,info])=>checkedQty(awb,sku)===info.qty);
      el('qStatus').style.color='#217346';el('qStatus').textContent='Đúng SKU · '+awb+' · '+(qty+1)+'/'+expected+(complete?' · Đã kiểm đủ đơn, có thể QC.':' · Tiếp tục quét sản phẩm.');
      saveScanState();render();focusScanner();return;
    }
    if(knownOrder&&orderRunning(knownOrder)){showScanFeedback(false,'Đơn đang chạy · Quét vận đơn mới để chuẩn bị lượt sau.');return;}if(knownOrder){revealRow(knownOrder);scanOrder=knownOrder;saveScanState();current={awb:knownOrder};showScanFeedback(false,'TRÙNG VẬN ĐƠN · '+code+' · Đã chọn đơn '+knownOrder+' để quét SKU.');if(((orders[knownOrder].barcode_version||0)<4||Object.values(orders[knownOrder].skus||{}).some(i=>!i.production_date||!i.expiration_date))&&!orders[knownOrder].done)act(async()=>{await command(`qc xem ${el('qSite').value} ${knownOrder}`);return 'Đã cập nhật mã vạch · '+knownOrder+' · Tiếp tục quét SKU.';});return;}
    if(!/^[A-Z0-9][A-Z0-9_-]{0,79}$/.test(code)){if(!orders[scanOrder]){scanOrder=null;saveScanState();}showScanFeedback(false,'MÃ KHÔNG HỢP LỆ · '+code+(orders[scanOrder]?' · Quét lại đúng SKU/UPC của đơn '+scanOrder+'.':''));render();return;}
    act(()=>lookupScannedOrder(code));
  };
  el('qEdit').onsubmit=e=>{e.preventDefault();act(async()=>{const {awb,sku}=current,g=Number(el('qGoodQty').value),d=Number(el('qDameQty').value),o=draft.orders[awb],kind=el('qCause').value,note=el('qNote').value.trim(),judge=el('qJudge').value.trim();if(![g,d].every(n=>Number.isSafeInteger(n)&&n>=0)||g+d!==o.skus[sku].qty)throw new Error('Tổng Good + Dame phải bằng SL WMS.');if(d&&(!note||!judge||/[|\r\n]/.test(note+judge)))throw new Error('Điền đủ hai remark, không dùng dấu |.');if(o.entries.filter(x=>x.sku===sku&&x.quality).length>1)throw new Error('SKU có cả WH và 3PL; dùng bảng QC cũ để sửa riêng từng loại.');await command(`qc lưu ${awb} ${sku} ${g} ${d} ${kind} ${el('qDegree').value} | ${note||'-'} | ${judge||'-'}`);checked.set(checkKey(awb,sku),g+d);saveScanState();el('qDialog').close();return 'Đã lưu · SKU '+sku+' đã kiểm đủ '+(g+d)+'/'+o.skus[sku].qty+'.';});};
  for(const[id,key]of[['qCopy','awb'],['qCopySku','sku']])el(id).onclick=async()=>{const value=copyTarget?.[key];closeMenu();if(!value)return;try{await navigator.clipboard.writeText(value);el('qStatus').textContent='Đã copy: '+value;}catch(_){el('qStatus').textContent='Không truy cập được clipboard. Mã cần copy: '+value;}};
  el('qClear').onclick=()=>act(async()=>{
    closeMenu();
    if(draft)await command('qc xóa');
    scanQueue.length=0;
    draft=null;restoredDraft=null;current=null;copyTarget=null;scanOrder=null;checked.clear();
    
    scanFeedback.hidden=true;el('qCode').classList.remove('qInputCorrect','qInputWrong');
    el('qDialog').close();el('qCode').value='';el('qSearch').value='';
    return 'Đã xóa tất cả đơn khỏi bảng. Lịch sử xử lý WMS vẫn được giữ.';
  });
  async function runQc(selected=null){cancelAuto();if(busy||runningQc||(draft?.running_orders||[]).length)return;let started=false;try{for(const [awb,o] of Object.entries(draft?.orders||{})){if(o.done||(selected&&!selected.includes(awb)))continue;for(const [sku,info] of Object.entries(o.skus)){if(checkedQty(awb,sku)!==info.qty)throw new Error('Chưa kiểm đủ hàng: '+awb+' · SKU '+sku+' · '+checkedQty(awb,sku)+'/'+info.qty);}}const g=el('qGood').value.trim().toUpperCase(),d=el('qDame').value.trim().toUpperCase(),b=el('qBackup').value.trim().toUpperCase();const entries=Object.values(draft?.orders||{}).filter(o=>!o.done&&(!selected||selected.includes(Object.keys(draft.orders).find(k=>draft.orders[k]===o)))).flatMap(o=>o.entries);for(const [quality,basket,label] of [[0,g,'Good'],[1,d,'Dame']]){if(entries.some(e=>e.quality===quality)&&!/^RIB[A-Z0-9_-]+$/.test(basket))throw new Error('Nhập rổ '+label+' cho hàng trong lượt.');if(basket&&!/^RIB[A-Z0-9_-]+$/.test(basket))throw new Error('Mã rổ '+label+' không hợp lệ.');}if(g&&d&&g===d)throw new Error('Rổ Good và Dame phải khác nhau.');if(b&&!/^RIB[A-Z0-9_-]+$/.test(b))throw new Error('Mã rổ phụ không hợp lệ.');if(b&&(b===g||b===d))throw new Error('Rổ phụ phải khác rổ chính.');started=true;const result=await command(`qc chạy ${g||'-'} ${d||'-'}${b?' backup '+b:''}`,selected);el('qStatus').style.color='';el('qStatus').textContent=result.message;}catch(error){if(selected)pauseAuto();el('qStatus').style.color='#991b1b';el('qStatus').textContent=error.message;}finally{let message=el('qStatus').textContent;if(started&&!busy)await act(async()=>{await command('qc danh sách');const failed=Object.entries(draft?.orders||{}).filter(([,o])=>!o.done&&o.error);if(failed.length){el('qStatus').style.color='#991b1b';message+=' · Lỗi đơn '+failed[0][0]+': '+failed[0][1].error;}return message;});}};
  el('qRun').onclick=()=>runQc();
  const autoBar=document.createElement('div');autoBar.className='ribbon';
  autoBar.innerHTML='<label><input id="qAuto" type="checkbox"> Tự chạy khi đủ 20 đơn</label><span id="qAutoStatus" role="status"></span><button id="qAutoHold" class="btn outline" type="button" hidden>Hoãn</button>';
  root.querySelector('.inventory-summary').before(autoBar);
  let autoDeadline=0,autoSignature='',autoPaused=false;
  function cancelAuto(){autoDeadline=0;autoSignature='';}
  function pauseAuto(){autoPaused=true;cancelAuto();el('qAutoHold').textContent='Tiếp tục tự chạy';}
  el('qAuto').onchange=()=>{autoPaused=false;cancelAuto();};
  el('qAutoHold').onclick=()=>{if(autoPaused){autoPaused=false;cancelAuto();}else pauseAuto();};
  function readyOrders(){return Object.entries(draft?.orders||{}).filter(([awb,o])=>
    !o.done&&!o.error&&Object.keys(o.skus||{}).length>0&&Object.entries(o.skus).every(([sku,info])=>
      checkedQty(awb,sku)===info.qty&&(o.entries||[]).filter(e=>e.sku===sku).reduce((n,e)=>n+e.qty,0)===info.qty
    )).map(([awb])=>awb).slice(0,20);}
  setInterval(()=>{
    const status=el('qAutoStatus'),hold=el('qAutoHold');
    hold.hidden=!el('qAuto').checked;
    if(!el('qAuto').checked){cancelAuto();status.textContent='';return;}
    if(autoPaused){status.textContent='Đã hoãn tự chạy';return;}
    hold.textContent='Hoãn';
    if(root.hidden||document.hidden||busy||runningQc||scanQueue.length||el('qDialog').open||(draft?.running_orders||[]).length){cancelAuto();status.textContent='Chờ lượt sẵn sàng';return;}
    const ids=readyOrders();
    if(ids.length<20){cancelAuto();status.textContent=ids.length+'/20 đơn sẵn sàng';return;}
    const signature=JSON.stringify([draft.id,ids.map(id=>[id,draft.orders[id]]),el('qGood').value,el('qDame').value,el('qBackup').value]);
    if(signature!==autoSignature){autoSignature=signature;autoDeadline=Date.now()+5000;}
    const seconds=Math.ceil((autoDeadline-Date.now())/1000);
    status.textContent='20 đơn đã sẵn sàng · Tự chạy sau '+Math.max(0,seconds)+' giây';
    if(seconds<=0){cancelAuto();runQc(ids).then(()=>{if(Object.values(draft?.orders||{}).some(o=>o.error))pauseAuto();});}
  },200);
  for(const action of ['Sheet','Rack'])el('q'+action).onclick=()=>act(async()=>{const b=el('qDame').value.trim().toUpperCase(),s=el('qSite').value;if(!/^RIB[A-Z0-9_-]+$/.test(b))throw new Error('Nhập rổ Dame.');return(await command(action==='Rack'?`rack ${s} ${b}`:`cập nhật sheet ${s} ${el('qPeriod').value} quality=Damage box=${b} loc=RS,trống`)).message;});
  el('qSite').onchange=()=>act(async()=>{const site=el('qSite').value;if(draft&&Object.values(draft.orders||{}).some(o=>!o.done)){el('qSite').value=draft.site;throw new Error('Còn đơn chưa hoàn tất ở kho '+draft.site+'. Hoàn tất hoặc chủ động xóa đơn trước khi đổi kho.');}if(draft)await command('qc xóa');scanOrder=null;checked.clear();el('qSite').value=site;return 'Đã chuyển kho '+site;});
  document.getElementById('demMode').onchange=e=>{const qc=e.target.value==='qc';document.body.classList.toggle('dem-qc-mode',qc);root.hidden=!qc;if(qc)act(async()=>{try{await command('qc danh sách');}catch(error){if(!error.message.includes('Gửi qc xem'))throw error;}return 'Good mặc định · Click dòng để sửa';});};
})();
