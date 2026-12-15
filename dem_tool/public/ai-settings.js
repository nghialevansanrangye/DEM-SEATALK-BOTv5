(() => {
  'use strict';
  const section = document.querySelector('#demSettings [data-section="overview"]');
  if (!section) return;
  const card = document.createElement('article');
  card.className = 'settings-card';
  card.innerHTML = `<h4>AI hội thoại tại máy</h4>
    <p>Không cần API key. Cần mở Ollama và tải model trước. Hội thoại giữ trong bộ nhớ tối đa 30 phút, tách theo tài khoản; đóng DEM sẽ xóa.</p>
    <label><input type="checkbox" data-ai="enabled"> Bật AI local</label>
    <label class="settings-field">Tên model local<input data-ai="model" maxlength="120" placeholder="qwen3:4b" autocomplete="off"></label>
    <div class="settings-actions"><button type="button" class="btn primary" data-ai="save">Lưu AI</button><button type="button" class="btn outline" data-ai="check">Kiểm tra kết nối</button></div>
    <p role="status" data-ai="status"></p>`;
  section.append(card);
  const el = name => card.querySelector(`[data-ai="${name}"]`);
  async function call(action, values) {
    const response = await fetch('/desktop/api/ai_settings', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({args:[action, values]})});
    const result = await response.json();
    if (!response.ok || !result.ok) throw Error(result.message || 'Chưa kết nối được AI.');
    return result;
  }
  async function load() {
    try { const state = await call('status'); el('enabled').checked = state.enabled; el('model').value = state.model; }
    catch (error) { el('status').textContent = error.message; }
  }
  async function run(action) {
    card.querySelectorAll('button').forEach(button => button.disabled = true);
    el('status').textContent = action === 'check' ? 'Đang kiểm tra model, lần đầu có thể mất một lúc…' : 'Đang lưu…';
    try {
      const result = await call(action, {enabled:el('enabled').checked, model:el('model').value.trim()});
      el('status').textContent = result.message;
    } catch (error) { el('status').textContent = error.message; }
    finally { card.querySelectorAll('button').forEach(button => button.disabled = false); }
  }
  el('save').onclick = () => run('save');
  el('check').onclick = () => run('check');
  void load();
})();

(() => {
  const section = document.querySelector('#demSettings [data-section="overview"]');
  if (!section) return;
  const card = document.createElement('article'); card.className = 'settings-card';
  card.innerHTML = `<h4>AI trực tuyến · câu hỏi công khai</h4>
    <p>Hội thoại công khai được lưu trên máy và gửi tới Google khi bật AI trực tuyến; tóm tắt khi dài. Xóa bằng nút Xóa hội thoại. Không gửi lịch sử nghiệp vụ DEM. Không nhập dữ liệu nội bộ. Hạn mức và phí theo dự án Google.</p>
    <label><input data-g="enabled" type="checkbox"> Cho phép AI trực tuyến</label>
    <label class="settings-field">Model AI trực tuyến<input data-g="model" type="text" style="-webkit-text-security:disc" maxlength="110" placeholder="Nhập model được cấp cho dự án" autocomplete="off" spellcheck="false" autocapitalize="off"></label>
    <label class="settings-field">API key<input data-g="key" type="text" style="-webkit-text-security:disc" maxlength="200" autocomplete="off" spellcheck="false" autocapitalize="off" placeholder="Để trống để giữ key đã lưu"></label>
    <p>Key lưu trong Windows Credential Manager, không nằm trong bộ cài DEM.</p>
    <div class="settings-actions"><button type="button" class="btn primary" data-g="save">Lưu AI trực tuyến</button><button type="button" class="btn outline" data-g="check">Kiểm tra bằng câu hỏi thử</button><button type="button" class="btn outline" data-g="delete">Tắt và xóa key</button></div><p role="status" data-g="status"></p>`;
  section.append(card);
  const el = name => card.querySelector(`[data-g="${name}"]`);
  async function call(action, values) {
    const response = await fetch('/desktop/api/gemini_settings', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({args:[action,values]})});
    const result = await response.json();
    if (!response.ok || !result.ok) throw Error(result.message || 'Chưa kết nối được AI trực tuyến.');
    return result;
  }
  async function load() {
    const state = await call('status'); el('enabled').checked = state.enabled; el('model').value = state.model;
    el('status').textContent = state.has_key ? 'Đã có API key được lưu an toàn.' : 'Chưa lưu API key.';
  }
  async function run(action) {
    card.querySelectorAll('button').forEach(b => b.disabled = true);
    el('status').textContent = 'Đang xử lý…';
    try {
      const result = await call(action, action === 'save' ? {enabled:el('enabled').checked, model:el('model').value.trim(), key:el('key').value.trim()} : undefined);
      el('key').value = '';
      if (action === 'delete') el('enabled').checked = false;
      el('status').textContent = result.message;
    } catch (error) { el('status').textContent = error.message; }
    finally { el('key').value = ''; card.querySelectorAll('button').forEach(b => b.disabled = false); }
  }
  ['save','check','delete'].forEach(action => el(action).onclick = () => run(action));
  void load().catch(error => el('status').textContent = error.message);
})();
