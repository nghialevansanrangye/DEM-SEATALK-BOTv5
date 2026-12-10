/* Arriving owns its dialog and API. The QC button only opens this existing workflow. */
(() => {
  'use strict';
  const mode = document.getElementById('demMode');
  const toolbar = document.querySelector('#nativeQc .review-table-toolbar');
  if (!mode || !toolbar) return;
  const opener = document.createElement('button');
  opener.id = 'qArriving'; opener.type = 'button'; opener.className = 'btn outline';
  opener.textContent = 'Arriving'; opener.setAttribute('aria-haspopup', 'dialog');
  opener.setAttribute('aria-controls', 'arrivingDialog');
  opener.setAttribute('aria-expanded', 'false');
  toolbar.querySelector('h2').after(opener);
  const dialog = document.createElement('dialog');
  dialog.id = 'arrivingDialog'; dialog.setAttribute('aria-labelledby', 'arrTitle');
  const panel = document.createElement('section');
  panel.id = 'arrivingPanel'; panel.hidden = true;
  panel.innerHTML = `
    <header class="arr-heading"><div><h2 id="arrTitle">Arriving</h2><p>Nhận hàng trả · Scan liên tục, xử lý theo lượt</p></div><span id="arrAccount"></span><button id="arrClose" type="button" class="btn outline" aria-label="Đóng Arriving, về bảng QC">Đóng</button></header>
    <div class="arr-scanbar"><form id="arrScan"><label class="arr-sr" for="arrCode">Vận đơn / ASN</label><input id="arrCode" placeholder="Quét vận đơn / ASN rồi Enter" autocomplete="off" maxlength="80"><button class="btn primary">Quét mã</button></form>
    <label>Kho<select id="arrSite"><option value="AUTO">Tự xác định</option><option>VNDL</option><option>VNDB</option></select></label>
    <label>Nhà vận chuyển<select id="arrCarrier"><option>SPX</option><option>GHN</option><option value="OTHER">Khác</option></select></label>
    <label>Tình trạng kiện<select id="arrQuality"><option>Good</option><option>Damage</option></select></label></div>
    <div id="arrNotice" role="status" aria-live="polite">Đăng nhập WMS để khôi phục danh sách của bạn.</div>
    <div class="arr-toolbar"><strong id="arrCounts">0 đơn</strong><button id="arrRun" class="btn primary">Chạy Arriving</button><button id="arrStop" class="btn outline" disabled>Dừng sau đơn này</button><button id="arrRetry" class="btn outline">Thử lại / Đối chiếu</button><input id="arrSearch" placeholder="Tìm vận đơn / ASN" aria-label="Tìm vận đơn hoặc ASN"></div>
    <div class="arr-table"><table><thead><tr><th>STT</th><th>Vận đơn</th><th>Kho</th><th>3PL</th><th>Tình trạng kiện</th><th>Kết quả WMS</th><th>ASN</th><th>Thao tác</th></tr></thead><tbody id="arrRows"></tbody></table><p id="arrEmpty">Chưa có đơn. Quét mã hoặc nhập danh sách để bắt đầu.</p></div>
    <footer class="arr-toolbar"><button id="arrImport" class="btn outline">Nhập danh sách / Excel</button><button id="arrExport" class="btn outline">Xuất Excel</button><button id="arrPrint" class="btn outline">In phiếu</button><button id="arrArchive" class="btn outline">Lưu trữ đơn hoàn tất</button><span>Đơn mới trong lúc chạy sẽ chờ lượt sau · Danh sách được lưu tự động</span></footer>
    <dialog id="arrImportDialog"><form id="arrImportForm"><h2>Nhập vận đơn</h2><p>Mỗi dòng một mã, tối đa 500 mã. Kho, nhà vận chuyển và Good/Damage lấy theo lựa chọn trên màn hình.</p><button id="arrTemplate" type="button" class="btn outline">Tải Excel mẫu</button><label>Đọc file XLSX / CSV<input id="arrFile" type="file" accept=".xlsx,.csv"></label><textarea id="arrCodes" rows="10" placeholder="SPXVN…&#10;SPXVN…" aria-label="Danh sách vận đơn"></textarea><p id="arrImportError" role="status"></p><div class="arr-toolbar"><button class="btn primary">Thêm vào danh sách</button><button id="arrImportClose" type="button" class="btn outline">Đóng</button></div></form></dialog>`;
  dialog.append(panel); document.body.append(dialog);
  const el = id => panel.querySelector('#' + id);
  const labels = {pending:'Chờ chạy', checking:'Đang tra đơn', submitting:'Đang Arrive', done:'Đã Arrive', error:'Lỗi', uncertain:'Cần đối chiếu'};
  let rows = [], running = false, account = '', polling = false, snapshot = '', chain = Promise.resolve();
  function notice(message, error = false) {
    el('arrNotice').textContent = message; el('arrNotice').classList.toggle('arr-error', error);
  }
  function text(parent, tag, value) {
    const node = document.createElement(tag); node.textContent = String(value ?? ''); parent.append(node); return node;
  }
  function controls() {
    const pending = rows.some(row => row.state !== 'done');
    el('arrRun').disabled = running || !pending;
    el('arrRetry').disabled = running || !rows.some(row => ['error', 'uncertain'].includes(row.state));
    el('arrStop').disabled = !running;
    el('arrExport').disabled = el('arrPrint').disabled = !rows.length;
    el('arrArchive').disabled = running || !rows.some(row => row.state === 'done');
  }
  function render() {
    controls();
    el('arrAccount').textContent = account ? 'Tài khoản ' + account : '';
    const count = state => rows.filter(row => row.state === state).length;
    el('arrCounts').textContent = `${rows.length} đơn · ${count('done')} đã Arrive · ${count('error')} lỗi · ${count('uncertain')} cần đối chiếu`;
    const query = el('arrSearch').value.trim().toUpperCase();
    const visible = rows.filter(row => (row.code + ' ' + row.asn).includes(query));
    el('arrRows').replaceChildren(); el('arrEmpty').hidden = visible.length > 0;
    el('arrEmpty').textContent = rows.length ? 'Không có đơn khớp tìm kiếm.' : 'Chưa có đơn. Quét mã hoặc nhập danh sách để bắt đầu.';
    for (const [index, row] of visible.entries()) {
      const tr = document.createElement('tr'); tr.className = 'arr-state-' + row.state;
      for (const value of [index + 1, row.code, row.site || (row.requested_site === 'AUTO' ? 'Tự xác định' : row.requested_site), row.carrier]) text(tr, 'td', value);
      const quality = document.createElement('select');
      quality.setAttribute('aria-label', 'Tình trạng kiện ' + row.code);
      for (const name of ['Good','Damage']) { const opt = text(quality, 'option', name); opt.value = name; }
      quality.value = row.quality; quality.disabled = running || !['pending','error'].includes(row.state);
      quality.onchange = () => void act('edit', {id:row.id, quality:quality.value});
      const cell = document.createElement('td'); cell.append(quality); tr.append(cell);
      const result = text(tr, 'td', labels[row.state]); text(result, 'small', row.message);
      text(tr, 'td', row.asn);
      const actions = document.createElement('td');
      if (['pending','error'].includes(row.state)) {
        const remove = text(actions, 'button', 'Xóa'); remove.type = 'button'; remove.className = 'btn outline'; remove.disabled = running;
        remove.onclick = () => void act('remove', {id:row.id});
      }
      tr.append(actions); el('arrRows').append(tr);
    }
  }
  function call(action, payload = {}) {
    // Serialize UI requests so an older poll cannot overwrite a successful scan.
    const result = chain.then(async () => {
      const response = await fetch('/desktop/api/arriving', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({args:[action,payload]})});
      if (!response.ok) throw new Error('Không kết nối được DEM · HTTP ' + response.status);
      const data = await response.json();
      if (!data.ok) throw new Error(data.error || 'Chưa hoàn tất Arriving.');
      if (Array.isArray(data.rows)) {
        const ended = running && !data.running;
        rows = data.rows; running = data.running; account = data.account;
        const next = JSON.stringify([rows,running,account]);
        if (next !== snapshot) { snapshot = next; render(); }
        if (ended) notice('Lượt xử lý đã dừng. Kiểm tra kết quả từng đơn; đơn mới có thể chạy tiếp.');
      }
      return data;
    });
    chain = result.catch(() => {}); return result;
  }
  async function act(action, payload = {}) {
    try { const result = await call(action,payload); if (result.message) notice(result.message); return result; }
    catch (error) { render(); notice(error.message,true); return null; }
  }
  function options(codes) { return {codes, site:el('arrSite').value, carrier:el('arrCarrier').value, quality:el('arrQuality').value}; }
  el('arrScan').onsubmit = event => {
    event.preventDefault(); const code = el('arrCode').value.trim(); if (!code) return;
    const payload = options([code]); el('arrCode').value = ''; el('arrCode').focus();
    void call('add', payload).then(result => notice(code + ' · ' + result.message)).catch(error => {
      notice('Chưa xác nhận lưu ' + code + ' · ' + error.message + ' Quét lại mã này để kiểm tra.', true);
      if (!el('arrCode').value) el('arrCode').value = code;
    });
  };
  el('arrRun').onclick = () => void act('run');
  el('arrRetry').onclick = () => void act('retry');
  el('arrStop').onclick = () => void act('stop');
  el('arrSearch').oninput = render;
  el('arrArchive').onclick = () => void act('archive');
  function download(file) {
    const bytes = Uint8Array.from(atob(file.content), char => char.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bytes], {type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}));
    const link = document.createElement('a'); link.href = url; link.download = file.filename; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  el('arrExport').onclick = async () => { const file = await act('export'); if (file) download(file); };
  el('arrTemplate').onclick = async () => { const file = await act('template'); if (file) download(file); };
  el('arrImport').onclick = () => { el('arrImportError').textContent = ''; el('arrImportDialog').showModal(); el('arrCodes').focus(); };
  el('arrImportClose').onclick = () => el('arrImportDialog').close();
  el('arrFile').onchange = async () => {
    const file = el('arrFile').files[0]; if (!file) return;
    try {
      if (file.size > 2 * 1024 * 1024) throw new Error('File tối đa 2 MB.');
      const bytes = new Uint8Array(await file.arrayBuffer()); let raw = '';
      for (let index = 0; index < bytes.length; index += 8192) raw += String.fromCharCode(...bytes.subarray(index,index+8192));
      const result = await call('import', {kind:file.name.split('.').pop().toLowerCase(),content:btoa(raw)});
      el('arrCodes').value = result.codes.join('\n'); el('arrImportError').textContent = `${result.codes.length} mã đã đọc. Kiểm tra rồi bấm Thêm.`;
    } catch (error) { el('arrImportError').textContent = error.message; }
    finally { el('arrFile').value = ''; }
  };
  el('arrImportForm').onsubmit = async event => {
    event.preventDefault();
    try {
      const result = await call('add',options(el('arrCodes').value.split(/\r?\n/).map(value => value.trim()).filter(Boolean)));
      notice(result.message); el('arrCodes').value = ''; el('arrImportDialog').close();
    } catch (error) { el('arrImportError').textContent = error.message; }
  };
  el('arrPrint').onclick = () => { if (rows.length) window.print(); };
  async function refresh() {
    if (polling || panel.hidden) return;
    polling = true;
    try { await call('status'); }
    catch (error) { rows = []; account = ''; snapshot = ''; render(); notice(error.message, true); }
    finally { polling = false; }
  }
  function open() {
    if (dialog.open) return;
    panel.hidden = false;
    dialog.showModal(); document.body.classList.add('arriving-dialog-open');
    opener.setAttribute('aria-expanded', 'true');
    void refresh(); el('arrCode').focus({preventScroll:true});
  }
  function close() {
    if (el('arrImportDialog').open) el('arrImportDialog').close();
    if (dialog.open) dialog.close();
  }
  opener.onclick = open;
  el('arrClose').onclick = close;
  dialog.addEventListener('close', event => {
    if (event.target !== dialog || dialog.open) return;
    panel.hidden = true; document.body.classList.remove('arriving-dialog-open');
    opener.setAttribute('aria-expanded', 'false');
    if (mode.value === 'qc') document.getElementById('qCode')?.focus({preventScroll:true});
  });
  mode.addEventListener('change', () => { if (mode.value !== 'qc') close(); });
  const timer = setInterval(() => void refresh(), 1800);
  window.addEventListener('pagehide', () => clearInterval(timer), {once:true});
  render();
  if (new URLSearchParams(location.search).get('mode') === 'arriving') {
    mode.value = 'qc'; mode.dispatchEvent(new Event('change')); open();
  }
})();
