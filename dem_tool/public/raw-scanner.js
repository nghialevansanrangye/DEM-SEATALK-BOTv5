/* Raw Input only routes complete frames into existing scan entry points. */
(() => {
  'use strict';
  const fields = [
    ['qCode', input => input.form.requestSubmit()],
    ['arrCode', input => input.form.requestSubmit()],
    ['scanInput', input => window.makeScan(input.value)],
  ].map(([id, submit]) => ({input:document.getElementById(id), submit})).filter(x => x.input);
  if (!fields.length) return;
  const owner = crypto.randomUUID();
  let enabled = false, learning = false, candidate = null, ack = 0;
  let epoch = 0, current = null, pending = false, injecting = false, changing = false;
  let message = '', requestChain = Promise.resolve();
  const deliveries = [];
  let delivering = false;
  const visible = input => !input.disabled && input.getClientRects().length > 0 &&
    !input.closest('[hidden],.hidden') &&
    (!document.querySelector('dialog[open]') || input.closest('dialog') === [...document.querySelectorAll('dialog[open]')].at(-1));
  function target() {
    if (!enabled || !document.hasFocus() || document.hidden) return null;
    return fields.find(x => x.input === document.activeElement && visible(x.input)) || null;
  }
  function refreshTarget() {
    const next = target();
    if (next !== current) { current = next; epoch++; }
    return current?.input.id || '';
  }
  function paint() {
    for (const field of fields) {
      field.input.readOnly = enabled || field.readOnly;
      field.toggle.textContent = enabled ? 'Tắt máy quét' : 'Máy quét USB';
      field.toggle.disabled = changing;
      field.confirm.hidden = !enabled || !learning || !candidate || candidate.count < 2;
      // Existing .btn display rules override the browser's default [hidden] style.
      field.confirm.style.display = field.confirm.hidden ? 'none' : '';
      field.confirm.disabled = changing;
      field.status.textContent = candidate && learning
        ? `Ghép thử: ${candidate.code} (${candidate.count}/2). Kiểm tra đúng mã rồi bấm Xác nhận máy quét.`
        : message;
      field.status.style.display = field.status.textContent ? 'block' : 'none';
    }
  }
  function call(action, payload) {
    const result = requestChain.then(async () => {
      const abort = new AbortController();
      const timer = setTimeout(() => abort.abort(), 2500);
      try {
        const response = await fetch('/desktop/api/raw_scanner', {method:'POST',
          headers:{'Content-Type':'application/json'}, signal:abort.signal,
          body:JSON.stringify({args:[action, {owner, ...payload}]})});
        const data = await response.json();
        if (!response.ok || data.ok === false) {
          const error = Error(data.error || 'Không kết nối được máy quét.');
          error.rejected = true; throw error;
        }
        return data;
      } finally { clearTimeout(timer); }
    });
    requestChain = result.catch(() => {});
    return result;
  }
  async function toggle(field) {
    if (changing) return;
    changing = true;
    const starting = !enabled;
    try {
      if (enabled) {
        // Remain readonly until the receiver has acknowledged stopping.
        await call('stop', {});
        enabled = learning = false; candidate = null; current = null; epoch++;
        message = 'Đã tắt Raw Input. Chuyển bộ gõ sang tiếng Anh nếu quét theo cách cũ.';
      } else {
        enabled = learning = true; candidate = null; ack = 0; epoch++;
        paint(); field.input.value = ''; field.input.focus(); refreshTarget();
        const data = await call('start', {target:current?.input.id || '', epoch:String(epoch), ack});
        message = data.message + ' Dùng máy quét USB HID, bàn phím US, kết thúc bằng Enter.';
      }
    } catch (error) {
      if (starting && error.rejected) { enabled = learning = false; current = null; epoch++; }
      // A timed-out start may have succeeded. Keep fields protected until Stop succeeds.
      message = error.message + ' Chưa nhận mã; bấm Tắt máy quét rồi thử lại.';
    } finally { changing = false; paint(); }
  }
  async function confirm(field) {
    if (changing) return;
    changing = true; paint();
    try {
      const data = await call('confirm', {});
      learning = data.learning; candidate = null; message = data.message;
      field.input.value = ''; field.input.focus(); current = null; epoch++;
    } catch (error) { message = error.message; }
    finally { changing = false; paint(); }
  }
  for (const field of fields) {
    field.readOnly = field.input.readOnly;
    field.toggle = document.createElement('button');
    field.toggle.type = 'button'; field.toggle.className = 'btn outline';
    field.toggle.dataset.rawScanner = 'true';
    field.toggle.onclick = () => void toggle(field);
    field.confirm = document.createElement('button');
    field.confirm.type = 'button'; field.confirm.className = 'btn outline';
    field.confirm.dataset.rawScanner = 'true';
    field.confirm.textContent = 'Xác nhận máy quét'; field.confirm.hidden = true;
    field.confirm.onclick = () => void confirm(field);
    field.status = document.createElement('small'); field.status.setAttribute('role','status');
    field.status.style.cssText = 'display:block;flex-basis:100%;white-space:normal';
    const container = field.input.closest('.scan-row,form');
    container.style.flexWrap = 'wrap';
    container.append(field.toggle,field.confirm,field.status);
  }
  // Capture before existing listeners. Readonly also blocks native composition and
  // UniKey's text replacement. Remarks/search inputs are deliberately excluded.
  for (const name of ['keydown','keypress','beforeinput','paste','drop']) {
    document.addEventListener(name, event => {
      if (!enabled || injecting || !fields.some(x => x.input === event.target)) return;
      if (name === 'keydown' && event.key === 'Tab') return;
      event.preventDefault(); event.stopImmediatePropagation();
    }, true);
  }
  document.addEventListener('submit', event => {
    if (enabled && !injecting && fields.some(x => x.input.form === event.target)) {
      event.preventDefault(); event.stopImmediatePropagation();
    }
  }, true);
  document.addEventListener('click', event => {
    if (enabled && !injecting && event.target.closest('#scanButton')) {
      event.preventDefault(); event.stopImmediatePropagation();
    }
  }, true);
  for (const name of ['focusin','focusout','visibilitychange']) {
    document.addEventListener(name, () => { current = null; epoch++; }, true);
  }
  window.addEventListener('blur', () => { current = null; epoch++; });
  async function drain() {
    if (delivering) return;
    delivering = true;
    try {
      while (deliveries.length) {
        const event = deliveries.shift(), field = target();
        if (!enabled || changing || learning || !field || event.target !== field.input.id ||
            event.epoch !== String(epoch)) {
          message = 'Đã chuyển ô trong lúc nhận mã. Quét lại tại ô cần dùng.'; continue;
        }
        field.input.value = event.code;
        try {
          injecting = true;
          const result = field.submit(field.input);
          injecting = false;
          await result;
        } finally { injecting = false; }
      }
    } catch (error) {
      deliveries.length = 0;
      message = 'Chưa xử lý được mã. Kiểm tra kết quả trước khi quét lại. ' + error.message;
    } finally { delivering = false; paint(); }
  }
  async function poll() {
    if (!enabled || changing || pending) return;
    pending = true;
    try {
      const id = refreshTarget(), sentEpoch = String(epoch);
      const data = await call('poll', {target:id, epoch:sentEpoch, ack});
      learning = data.learning; candidate = data.candidate; message = data.message;
      for (const event of data.events || []) {
        if (event.id <= ack) continue;
        ack = event.id; // Repeated HTTP deliveries must never increment twice.
        const field = target();
        if (!enabled || changing || learning || !field || event.target !== field.input.id ||
            event.epoch !== String(epoch) || event.epoch !== sentEpoch) {
          message = 'Đã chuyển ô trong lúc nhận mã. Quét lại tại ô cần dùng.';
          continue;
        }
        if (!/^[A-Z0-9][A-Z0-9_-]{0,79}$/.test(event.code)) {
          message = 'Mã máy quét không hợp lệ. Quét lại.'; continue;
        }
        if (deliveries.length >= 128) {
          message = 'Hàng đợi đầy. Dừng quét và kiểm tra số lượng.'; continue;
        }
        deliveries.push(event);
      }
      void drain();
      paint();
    } catch (error) {
      message = 'Máy quét đang mất kết nối. ' + error.message + ' Kiểm tra mã vừa quét trước khi quét lại.';
      paint();
    } finally { pending = false; }
  }
  // Stop is best-effort on unload; the native focus lease expires in one second.
  window.addEventListener('pagehide', () => {
    if (enabled) void fetch('/desktop/api/raw_scanner', {method:'POST', keepalive:true,
      headers:{'Content-Type':'application/json'},body:JSON.stringify({args:['stop',{owner}]})});
  });
  setInterval(() => void poll(), 100);
  paint();
})();
