"use strict";

const byId = (id) => document.getElementById(id);
let qcDraft = null;
let qcAwb = "";
let qcEditing = null;
let qcNoteContext = '';
const qcWindow = location.pathname === "/qc";
const qcEmbedded = qcWindow && new URLSearchParams(location.search).get('embedded') === '1';

function qcSelected() { return qcDraft?.orders?.[qcAwb]; }
function qcFilterRows() {
  const query = byId('qc-search').value.trim().toLocaleLowerCase();
  const filter = byId('qc-filter').value;
  byId('qc-table-body').querySelectorAll('tr[data-status]').forEach(row => {
    row.hidden = !row.textContent.toLocaleLowerCase().includes(query) || (filter !== 'all' && row.dataset.status !== filter);
  });
}
function qcScanSku(sku) {
  if (busy) return;
  const order = qcSelected();
  if (!order?.skus[sku]) {
    byId('qc-message').classList.add('qc-error');
    byId('qc-message').textContent = 'SKU không thuộc đơn đang chọn: ' + sku; return;
  }
  const kind = byId('qc-kind').value;
  const entries = order.entries.filter(e => e.sku === sku);
  if (entries.reduce((n, e) => n + e.qty, 0) >= order.skus[sku].qty) {
    byId('qc-message').classList.add('qc-error');
    byId('qc-message').textContent = 'SKU đã đủ số lượng. Chuột phải để sửa nếu cần: ' + sku; return;
  }
  const entry = entries.find(e => e.kind === kind);
  qcEditing = null; byId('qc-sku').value = sku;
  byId('qc-qty').value = (entry?.qty || 0) + 1;
  qcItemSummary();
  if (kind !== 'good' && (!byId('qc-note').value.trim() || !byId('qc-judge-note').value.trim())) {
    byId('qc-message').textContent = 'Điền ghi chú QC và Judging cho Dame, rồi bấm Lưu SKU.';
    byId('qc-item-form').scrollIntoView({block:'nearest'}); byId('qc-note').focus(); return;
  }
  byId('qc-item-form').requestSubmit();
}
function qcMenuClose() { document.getElementById('qc-context-menu')?.remove(); }
function qcSelectRow(awb, sku) {
  qcAwb = awb; qcEditing = null; qcRender();
  byId('qc-sku').value = sku; qcItemSummary();
  if (qcEmbedded) {
    const entries = qcSelected().entries.filter(e => e.sku === sku);
    const entry = entries[0];
    byId('qc-kind').value = entry?.kind || 'good';
    byId('qc-qty').value = entry?.qty || qcSelected().skus[sku].qty;
    qcItemSummary(); qcFormState();
    const dialog = byId('qc-edit-dialog');
    if (!dialog.open) dialog.showModal();
  }
}
function qcContextMenu(event, awb, sku) {
  event.preventDefault();
  if (busy) return;
  qcMenuClose(); qcSelectRow(awb, sku);
  const menu = document.createElement('div'); menu.id = 'qc-context-menu'; menu.setAttribute('role', 'menu');
  const add = (label, action) => {
    const button = appendText(menu, 'button', label); button.type = 'button'; button.setAttribute('role', 'menuitem');
    button.onclick = () => { qcMenuClose(); action(); };
  };
  for (const [label, text] of [['Copy mã vận đơn', awb], ['Copy SKU', sku], ['Copy đơn + SKU', awb + '\t' + sku]]) {
    add(label, async () => {
      try { await navigator.clipboard.writeText(text); byId('qc-message').textContent = 'Đã copy: ' + text; }
      catch (_) { byId('qc-message').textContent = 'Chưa copy được. Mã: ' + text; }
    });
  }
  for (const [kind, label] of [['good', 'Sửa số lượng Good'], ['wh', 'Sửa Dame — WH'], ['3pl', 'Sửa Dame — 3PL']]) {
    add(label, () => {
      const entry = qcSelected().entries.find(e => e.sku === sku && e.kind === kind);
      qcEditing = entry || null; byId('qc-kind').value = kind;
      byId('qc-qty').value = entry?.qty || 1;
      byId('qc-degree').value = entry?.damage_degree === 5 ? '50' : '100';
      byId('qc-note').value = entry?.qc_note || ''; byId('qc-judge-note').value = entry?.judge_note || '';
      qcFormState(); byId('qc-item-form').scrollIntoView({block:'nearest'});
      byId('qc-qty').focus(); byId('qc-qty').select();
    });
  }
  add('Xóa đơn khỏi bảng chờ', () => byId('qc-delete-order').click());
  document.body.append(menu);
  menu.style.left = Math.max(8, Math.min(event.clientX, innerWidth - menu.offsetWidth - 8)) + 'px';
  menu.style.top = Math.max(8, Math.min(event.clientY, innerHeight - menu.offsetHeight - 8)) + 'px';
  menu.querySelector('button').focus();
}
function qcFormState() {
  const editable = !busy;
  byId("qc-panel").querySelectorAll("input,select,button").forEach(node => { node.disabled = !editable; });
  byId("qc-back").disabled = busy;
  byId("qc-run").disabled = busy || !qcDraft;
  byId("qc-clear").disabled = busy || !qcDraft;
  byId("qc-site").disabled = busy;
  byId("qc-damage-fields").hidden = byId("qc-kind").value === "good";
  byId("qc-note").required = byId("qc-kind").value !== "good";
  byId("qc-judge-note").required = byId("qc-kind").value !== "good";
  byId("qc-good-all").disabled = !editable || !qcSelected() || qcSelected().entries.some(e => e.quality !== 0);
  for (const id of ["qc-copy-awb", "qc-copy-sku"]) byId(id).disabled = busy || !qcSelected();
}
function qcItemSummary() {
  const order = qcSelected(), sku = byId("qc-sku").value;
  if (!order?.skus[sku]) return;
  const entries = order.entries.filter(e => e.sku === sku);
  const kind = byId('qc-kind').value;
  const context = [qcDraft?.site, qcAwb, sku, kind].join('/');
  if (context !== qcNoteContext) {
    qcNoteContext = context;
    const entry = entries.find(e => e.kind === kind);
    byId('qc-note').value = entry?.qc_note || '';
    byId('qc-judge-note').value = entry?.judge_note || '';
    byId('qc-degree').value = entry?.damage_degree === 5 ? '50' : '100';
  }
  byId("qc-item-summary").textContent = order.skus[sku].name + `\nCần QC: ${order.skus[sku].qty} · Đã khai báo: ` +
    (entries.map(e => `${e.kind.toUpperCase()} ${e.qty}`).join("; ") || "0");
}
function qcRender() {
  const table = byId("qc-table-body"); table.replaceChildren();
  const container = byId("qc-orders");
  container.replaceChildren();
  const orders = Object.entries(qcDraft?.orders || {});
  if (!qcDraft?.orders?.[qcAwb]) qcAwb = orders[0]?.[0] || "";
  let declared = 0, total = 0;
  for (const [awb, order] of orders) {
    const expected = Object.values(order.skus).reduce((n, s) => n + s.qty, 0);
    const entered = order.entries.reduce((n, e) => n + e.qty, 0);
    total += expected; declared += entered;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = `${awb}\n${entered}/${expected} sản phẩm · ${order.done ? "Đã nhận vào rổ" : entered === expected ? "Sẵn sàng" : "Chưa đủ"}`;
    button.classList.toggle("qc-order-ready", entered === expected);
    button.setAttribute("aria-pressed", String(awb === qcAwb));
    button.addEventListener("click", () => { qcAwb = awb; qcEditing = null; qcRender(); });
    container.append(button);
    for (const [sku, info] of Object.entries(order.skus)) {
      const entries = order.entries.filter(e => e.sku === sku);
      const count = entries.reduce((n,e) => n + e.qty, 0);
      const row = document.createElement("tr");
      row.dataset.status = order.error ? 'error' : order.done ? 'done' : count === info.qty ? 'ready' : 'missing';
      row.classList.add('qc-status-' + row.dataset.status);
      row.addEventListener('dblclick', () => {
        if (busy) return;
        qcSelectRow(awb, sku); byId('qc-item-form').scrollIntoView({block:'nearest'}); byId('qc-qty').focus();
      });
      row.addEventListener('click', event => { if (!event.target.closest('button') && !busy) qcSelectRow(awb, sku); });
      row.addEventListener('contextmenu', event => qcContextMenu(event, awb, sku));
      row.classList.toggle("qc-row-selected", awb === qcAwb);
      row.classList.toggle("qc-row-ready", count === info.qty);
      const values = [String(orders.findIndex(([id]) => id === awb) + 1), awb,
        sku + '\n' + info.name, String(info.qty), String(count),
        entries.map(e => `${e.kind === 'good' ? 'Good' : 'Dame ' + e.kind.toUpperCase()}: ${e.qty}`).join('\n') || '—',
        count === info.qty ? 'Đủ' : `Thiếu ${info.qty - count}`,
        order.error ? 'Lỗi — xử lý trên WMS: ' + order.error : order.local_edit ? 'Đã sửa trên bảng · chưa đổi WMS' : order.done ? 'Đã nhận vào rổ' : 'Chưa chạy'];
      for (const value of values) appendText(row, 'td', value);
      const actions = document.createElement('td');
      const choose = document.createElement('button'); choose.type = 'button'; choose.textContent = 'Chọn / sửa';
      choose.addEventListener('click', () => {
        qcAwb = awb; qcEditing = null; qcRender(); byId('qc-sku').value = sku; qcItemSummary();
        byId('qc-item-form').scrollIntoView({block:'nearest'});
      });
      const copy = document.createElement('button'); copy.type = 'button'; copy.textContent = 'Copy SKU';
      copy.addEventListener('click', async () => {
        try { await navigator.clipboard.writeText(sku); byId('qc-message').textContent = 'Đã copy: ' + sku; }
        catch (_) { byId('qc-message').textContent = 'Mã SKU: ' + sku; }
      });
      actions.append(choose, copy); row.append(actions); table.append(row);
    }
  }
  const select = byId("qc-sku"), oldSku = select.value;
  select.replaceChildren();
  for (const [sku, info] of Object.entries(qcSelected()?.skus || {})) {
    const option = document.createElement("option");
    option.value = sku; option.textContent = `${sku} · ${info.name} · SL ${info.qty}`;
    select.append(option);
  }
  if (qcSelected()?.skus[oldSku]) select.value = oldSku;
  byId("qc-item-form").hidden = !qcSelected();
  byId("qc-current-order").textContent = qcAwb || "Kiểm hàng trong đơn";
  byId("qc-summary").textContent = `${orders.length}/20 đơn · Đã khai báo ${declared}/${total} sản phẩm` +
    (qcDraft ? ` · ${({draft:"Chưa chạy",running:"Đang xử lý / chờ tiếp tục",done:"Hoàn tất"})[qcDraft.state]}` : "");
  if (qcDraft) byId("qc-site").value = qcDraft.site;
  if (qcDraft?.baskets) {
    byId("qc-good-basket").value = qcDraft.baskets[0];
    byId("qc-dame-basket").value = qcDraft.baskets[1];
  }
  qcItemSummary(); qcFormState();
  qcFilterRows();
  if (!orders.length) {
    const row = document.createElement('tr'), cell = document.createElement('td'); cell.colSpan = 9;
    cell.className = 'qc-empty'; cell.textContent = 'Chưa có đơn trong lượt. Quét vận đơn ở phía trên để bắt đầu.';
    row.append(cell); table.append(row);
  }
  const entries = byId("qc-entries"); entries.replaceChildren();
  for (const entry of qcSelected()?.entries || []) {
    const row = document.createElement("article"); row.className = "qc-entry qc-entry--" + (entry.quality ? "damage" : "good");
    appendText(row, "strong", `${entry.sku} · ${entry.kind.toUpperCase()} · SL ${entry.qty}`);
    if (entry.quality) appendText(row, "p", `Mức: ${entry.damage_degree === 10 ? "91–100%" : "41–50%"}\nQC: ${entry.qc_note}\nJudging: ${entry.judge_note}`);
    for (const action of ["Sửa", "Xóa"]) {
      const button = document.createElement("button"); button.type = "button"; button.textContent = action;
      button.disabled = busy;
      button.addEventListener("click", () => {
        if (action === "Xóa") {
          qcAction(async () => { await qcExecute(`qc bỏ ${qcAwb} ${entry.sku} ${entry.kind}`); qcEditing = null;
            byId("qc-message").textContent = "Đã xóa khai báo SKU."; }, "Đang xóa…");
        } else {
          qcEditing = entry;
          byId("qc-sku").value = entry.sku; byId("qc-kind").value = entry.kind;
          byId("qc-qty").value = entry.qty; byId("qc-degree").value = entry.damage_degree === 5 ? "50" : "100";
          byId("qc-note").value = entry.qc_note; byId("qc-judge-note").value = entry.judge_note;
          qcItemSummary(); qcFormState(); byId("qc-qty").focus();
          byId("qc-message").textContent = "Đang sửa khai báo. Bấm Lưu SKU để cập nhật.";
        }
      }); row.append(button);
    } entries.append(row);
  }
}
async function qcExecute(text) {
  const result = await call("execute", text);
  qcDraft = result.data?.qc_draft ?? null;
  return result;
}
async function qcAction(action, message) {
  if (busy) return;
  busy = true; setActionBusy(true); qcFormState();
  byId('qc-message').classList.remove('qc-error');
  byId("qc-message").textContent = message;
  try { await action(); }
  catch (error) {
    byId('qc-message').classList.add('qc-error');
    byId("qc-message").textContent = error.message;
    // Refresh durable state after partial success; never replay a write here.
    try { await qcExecute("qc danh sách"); } catch (_) { /* No saved draft yet. */ }
  } finally {
    busy = false; setActionBusy(false); qcRender();
  }
}
function qcBind() {
  if (qcEmbedded) {
    document.body.classList.add('qc-embedded');
    const dialog = document.createElement('dialog'); dialog.id = 'qc-edit-dialog';
    const close = appendText(dialog, 'button', 'Đóng ×'); close.type = 'button';
    close.addEventListener('click', () => dialog.close());
    dialog.append(document.querySelector('.qc-editor'));
    byId('qc-panel').append(dialog);
    const kind = byId('qc-kind');
    const dame = document.createElement('option'); dame.value = 'wh'; dame.textContent = 'Dame · WH (mặc định)';
    kind.options[1].replaceWith(dame);
  }
  byId('flow-site').addEventListener('change', () => {
    const site = byId('flow-site').value;
    document.querySelector('[data-flow=sheet]').textContent = 'Cập nhật Sheet ' + site;
    document.querySelector('[data-flow=rack]').textContent = 'Rack ' + site;
    byId('flow-result').textContent = 'Đang chọn ' + site + ' · Kiểm tra mã rổ trước khi chạy.';
    byId('flow-result').dataset.state = '';
  });
  for (const button of document.querySelectorAll('[data-flow]')) {
    button.addEventListener('click', () => {
      const action = button.dataset.flow, site = byId('flow-site').value;
      const output = byId('flow-result');
      const basket = byId('flow-basket').value.trim().toUpperCase();
      if (!/^RIB[A-Z0-9_-]+$/.test(basket)) {
        output.textContent = 'Nhập đúng mã rổ Dame RIB trước khi chạy.'; output.dataset.state = 'error'; return;
      }
      const command = action === 'sheet'
        ? `cập nhật sheet ${site} ${byId('flow-period').value} quality=Damage box=${basket} loc=RS,trống`
        : `rack ${site} ${basket}`;
      qcAction(async () => {
        output.textContent = 'Đang xử lý: ' + command; output.dataset.state = 'running';
        try {
          const result = await call('execute', command);
          output.textContent = result.message || 'Đã xử lý.'; output.dataset.state = 'done';
          byId('qc-message').textContent = result.message || 'Đã xử lý.';
        } catch (error) {
          output.textContent = error.message; output.dataset.state = 'error'; throw error;
        }
      }, 'Đang xử lý: ' + command);
    });
  }
  byId('qc-search').addEventListener('input', qcFilterRows);
  byId('qc-filter').addEventListener('change', qcFilterRows);
  byId('qc-export').addEventListener('click', () => {
    const lines = [['Kho','Vận đơn','SKU','Tên sản phẩm','SL WMS','Good','Dame WH','Dame 3PL','Ghi chú QC','Ghi chú Judging','Trạng thái']];
    for (const [awb, order] of Object.entries(qcDraft?.orders || {})) {
      for (const [sku, info] of Object.entries(order.skus)) {
        const entries = order.entries.filter(e => e.sku === sku);
        lines.push([qcDraft.site, awb, sku, info.name, info.qty,
          ...['good','wh','3pl'].map(kind => entries.filter(e => e.kind === kind).reduce((n,e) => n + e.qty, 0)),
          entries.map(e => e.qc_note).filter(Boolean).join(' | '), entries.map(e => e.judge_note).filter(Boolean).join(' | '),
          order.error || (order.done ? 'Đã nhận vào rổ' : 'Chưa hoàn tất')]);
      }
    }
    const csv = lines.map(line => line.map(value => {
      let text = String(value ?? ''); if (/^[=+@\-\t\r]/.test(text)) text = "'" + text;
      return '"' + text.replaceAll('"', '""') + '"';
    }).join(',')).join('\r\n');
    const url = URL.createObjectURL(new Blob(['\ufeff' + csv], {type:'text/csv;charset=utf-8'}));
    const link = document.createElement('a'); link.href = url; link.download = 'DEM-QC-' + (qcDraft?.site || 'report') + '.csv';
    link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  document.addEventListener('keydown', event => {
    if (!byId('qc-panel').hidden && event.key === 'F2') {
      event.preventDefault(); byId('qc-awb').focus(); byId('qc-awb').select();
    }
  });
  byId('qc-site').addEventListener('change', () => {
    const site = byId('qc-site').value;
    qcAction(async () => {
      if (qcDraft) await qcExecute('qc xóa');
      qcAwb = ''; qcEditing = null; byId('qc-site').value = site;
      byId('qc-message').textContent = 'Đã chuyển sang ' + site + '. Bảng chờ mới đã sẵn sàng; lịch sử lượt cũ vẫn được lưu.';
    }, 'Đang chuyển kho…');
  });
  document.addEventListener('click', event => { if (!event.target.closest('#qc-context-menu')) qcMenuClose(); });
  document.addEventListener('keydown', event => { if (event.key === 'Escape') qcMenuClose(); });
  window.addEventListener('resize', qcMenuClose);
  document.addEventListener('scroll', qcMenuClose, true);
  // Arrange the existing, functional controls into the compact scanner workbench.
  const panel = byId('qc-panel'), toolbar = document.createElement('div'); toolbar.className = 'qc-control-bar';
  panel.prepend(toolbar);
  panel.prepend(panel.querySelector('.dem-ops-heading'));
  appendText(toolbar, 'h2', '01 · QC & Receiving').className = 'dem-stage-title';
  toolbar.prepend(toolbar.lastElementChild);
  byId('qc-run').textContent = 'Run QC → Judging → Receiving';
  const scan = byId('qc-scan-form');
  const baskets = byId('qc-good-basket').closest('.qc-grid');
  toolbar.append(baskets, scan);
  const commands = document.createElement('div'); commands.className = 'qc-command-bar';
  commands.append(byId('qc-run'), byId('qc-clear'), byId('qc-back'));
  toolbar.append(commands, byId('qc-message'));
  const history = document.createElement('details'); history.className = 'qc-history';
  appendText(history, 'summary', 'Nhật ký thao tác');
  const log = appendText(history, 'div', ''); log.setAttribute('role', 'log'); toolbar.append(history);
  let lastMessage = '';
  new MutationObserver(() => {
    const message = byId('qc-message').textContent;
    if (!message || message === lastMessage) return;
    lastMessage = message;
    appendText(log, 'p', new Date().toLocaleTimeString('vi-VN') + ' · ' + message);
    while (log.children.length > 80) log.firstElementChild.remove();
    log.scrollTop = log.scrollHeight;
  }).observe(byId('qc-message'), {childList:true, characterData:true, subtree:true});
  const queue = panel.querySelector('.qc-queue'); queue.prepend(byId('qc-summary'));
  panel.querySelector('.qc-header').hidden = true;
  panel.querySelector('.qc-footer').hidden = true;
  for (const [id, value] of [["qc-copy-awb", () => qcAwb], ["qc-copy-sku", () => byId("qc-sku").value]]) {
    byId(id).addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(value()); byId("qc-message").textContent = "Đã copy: " + value(); }
      catch (_) { byId("qc-message").textContent = "Chưa copy được. Mã: " + value(); }
    });
  }
  byId("qc-delete-order").addEventListener("click", () => {
    if (!qcAwb || busy) return;
    qcAction(async () => { await qcExecute(`qc bỏ ${qcAwb}`); qcEditing = null;
      byId("qc-message").textContent = "Đã xóa đơn khỏi danh sách chờ."; }, "Đang xóa đơn…");
  });
  byId("qc-open").addEventListener("click", () => {
    if (busy) return;
    if (!qcWindow) { call("open_qc").catch(error => showMessage(error.message, true)); return; }
    setSettingsOpen(false);
    for (const id of ["chat-messages", "chat-command-library", "command-form"]) byId(id).hidden = true;
    byId("qc-panel").hidden = false;
    qcAction(async () => {
      try { await qcExecute("qc danh sách"); } catch (error) {
        if (!error.message.includes("Gửi qc xem")) throw error;
      }
      byId("qc-message").textContent = "Quét vận đơn để thêm. Click chọn dòng, chuột phải để copy, sửa Good/Dame hoặc xóa. Sửa trên bảng không thay đổi các bước đã ghi WMS.";
    }, "Đang đọc lượt đã lưu…").then(() => byId("qc-awb").focus());
  });
  byId("qc-back").addEventListener("click", () => {
    if (busy) return;
    if (qcWindow) call("close_qc").catch(error => { byId("qc-message").textContent = error.message; });
    else setSettingsOpen(false);
  });
  byId("qc-scan-form").addEventListener("submit", event => {
    event.preventDefault();
    const awb = byId("qc-awb").value.trim().toUpperCase();
    if (/^\d+_\d+$/.test(awb)) { byId('qc-awb').value = ''; qcScanSku(awb); return; }
    if (qcDraft?.orders?.[awb]) {
      qcAwb = awb; qcRender();
      byId('qc-message').classList.add('qc-error');
      byId('qc-message').textContent = 'TRÙNG VẬN ĐƠN: ' + awb + ' — đơn đã có trong bảng chờ.';
      byId('qc-awb').value = ''; byId('qc-awb').focus(); return;
    }
    if (!/^[A-Z0-9][A-Z0-9_-]{0,79}$/.test(awb)) { byId("qc-message").textContent = "Mã vận đơn không hợp lệ."; return; }
    qcAction(async () => {
      await qcExecute(`qc xem ${byId("qc-site").value} ${awb}`);
      qcAwb = awb; byId("qc-awb").value = "";
      byId("qc-message").textContent = "Đã hiện SKU trong đơn. Chọn chất lượng theo hàng thực tế.";
    }, "Đang lấy SKU từ WMS…").then(() => byId("qc-awb").focus());
  });
  byId("qc-sku-scan").addEventListener("keydown", event => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    const sku = event.target.value.trim(); event.target.value = ''; qcScanSku(sku);
  });
  byId("qc-sku").addEventListener("change", qcItemSummary);
  byId("qc-kind").addEventListener("change", () => { qcEditing = null; qcItemSummary(); qcFormState(); });
  byId("qc-item-form").addEventListener("submit", event => {
    event.preventDefault();
    const sku = byId("qc-sku").value, qty = Number(byId("qc-qty").value), kind = byId("qc-kind").value;
    if (!Number.isSafeInteger(qty) || qty < 1 || !qcSelected()?.skus[sku]) return;
    let command = `qc good ${qcAwb} ${sku} ${qty}`;
    if (kind !== "good") {
      const qc = byId("qc-note").value.trim(), judge = byId("qc-judge-note").value.trim();
      if (!qc || !judge || /[|\r\n]/.test(qc + judge)) { byId("qc-message").textContent = "Điền hai ghi chú, không dùng dấu | hoặc xuống dòng."; return; }
      command = `qc dame ${qcAwb} ${sku} ${qty} ${kind} ${byId("qc-degree").value} | ${qc} | ${judge}`;
    }
    qcAction(async () => {
      if (qcEditing && (qcEditing.sku !== sku || qcEditing.kind !== kind)) {
        byId("qc-message").textContent = "Để đổi SKU hoặc loại Good/Dame, xóa khai báo cũ rồi lưu loại mới.";
        return;
      }
      await qcExecute(command);
      qcEditing = null;
      byId("qc-message").textContent = "Đã lưu khai báo trên bảng. Các bước đã ghi WMS được giữ nguyên.";
    }, "Đang lưu khai báo…").then(() => byId("qc-awb").focus());
  });
  byId("qc-good-all").addEventListener("click", () => {
    const order = qcSelected();
    if (!order || order.entries.some(e => e.quality !== 0)) return;
    qcAction(async () => {
      for (const [sku, info] of Object.entries(order.skus)) await qcExecute(`qc good ${qcAwb} ${sku} ${info.qty}`);
      byId("qc-message").textContent = "Đã khai báo cả đơn Good. Quét vận đơn tiếp theo.";
    }, "Đang lưu cả đơn Good…").then(() => byId("qc-awb").focus());
  });
  byId("qc-run").addEventListener("click", () => {
    const good = byId("qc-good-basket").value.trim().toUpperCase(), dame = byId("qc-dame-basket").value.trim().toUpperCase();
    if (![good, dame].every(v => /^RIB[A-Z0-9_-]+$/.test(v)) || good === dame) {
      byId("qc-message").textContent = "Nhập hai mã rổ RIB khác nhau: Good và Dame."; return;
    }
    qcAction(async () => {
      const result = await qcExecute(`qc chạy ${good} ${dame}`);
      byId("qc-message").textContent = result.message;
    }, "Đang chạy QC → Judging → Receiving. Chờ kết quả, không đóng ứng dụng…");
  });
  byId("qc-clear").addEventListener("click", () => qcAction(async () => {
    const result = await qcExecute("qc xóa"); qcAwb = "";
    byId("qc-message").textContent = result.message;
  }, "Đang xóa lượt khai báo…"));
  if (qcWindow) {
    document.body.classList.add("qc-window");
    byId("chat-panel").hidden = false;
    byId("qc-open").click();
  }
}
document.addEventListener("DOMContentLoaded", qcBind);
let busy = false;
let refreshing = false;
let wmsCheckRunning = false;
let wmsLoginRunning = false;
let chatOpen = false;
let chatSettingsOpen = false;
let windowChanging = false;
const chatControls = new Set([
  "chat-launcher",
  "chat-settings",
  "chat-minimize",
  "open-workbench",
  "quit-bot",
]);

function scrollChat() {
  const messages = byId("chat-messages");
  messages.scrollTop = messages.scrollHeight;
}

function applyChatVisibility(open) {
  chatOpen = open;
  byId("chat-panel").hidden = !open;
  const launcher = byId("chat-launcher");
  launcher.hidden = open;
  document.body.classList.toggle("is-chat-open", open);
  launcher.setAttribute("aria-expanded", String(open));
  launcher.setAttribute(
    "aria-label",
    open ? "Thu nhỏ DEM Bot vào góc màn hình" : "Mở DEM Bot",
  );
  if (open) {
    requestAnimationFrame(() => {
      if (chatOpen) {
        byId(chatSettingsOpen ? "chat-settings" : "command").focus({ preventScroll: true });
        scrollChat();
      }
    });
  } else {
    launcher.focus({ preventScroll: true });
  }
}

function syncWindowControls() {
  byId("chat-launcher").disabled = windowChanging;
}

async function setChatOpen(open) {
  if (!open) { await call('quit_bot'); return true; }
  applyChatVisibility(true);
  return true;
}

function setSettingsOpen(open) {
  byId("qc-panel").hidden = true;
  chatSettingsOpen = open;
  byId("chat-settings-panel").hidden = !open;
  byId("chat-messages").hidden = open;
  byId("chat-command-library").hidden = open;
  byId("command-form").hidden = open;
  byId("chat-settings").setAttribute("aria-expanded", String(open));
  if (!open && chatOpen) byId("command").focus({ preventScroll: true });
}

function setChatConnection(online) {
  byId("chat-status").textContent = online ? "Sẵn sàng" : "Đang chờ app";
  byId("chat-launcher-status").classList.toggle("is-online", online);
}

function appendChatMessage(role, text, pending = false) {
  const message = document.createElement("article");
  message.className = `chat-message chat-message--${role}`;
  message.setAttribute("aria-label", role === "user" ? "Bạn" : "DEM Bot");
  if (pending) {
    message.classList.add("chat-message--pending");
    message.setAttribute("aria-busy", "true");
  }
  appendText(message, "p", text);
  const output = byId("command-result");
  output.append(message);
  // Keep this window's conversation bounded; closing the panel preserves it.
  while (output.children.length > 60) output.firstElementChild.remove();
  scrollChat();
  return message;
}

function setActionBusy(value) {
  document.querySelectorAll("button").forEach((button) => {
    if (!chatControls.has(button.id)) button.disabled = value;
  });
  syncWmsCheckButton();
  syncWindowControls();
}

function showMessage(text, error = false) {
  const node = byId("message");
  node.textContent = text;
  node.className = error ? "chat-notice error" : "chat-notice";
}

async function call(method, ...args) {
  const response = await fetch("/desktop/api/" + encodeURIComponent(method), {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ args }),
  });
  if (!response.ok)
    throw new Error(
      response.status === 403
        ? "Phiên giao diện không còn hiệu lực. Mở lại bot để tiếp tục."
        : "Chưa kết nối được ứng dụng bot. HTTP " + response.status + ".",
    );
  if (!(response.headers.get("Content-Type") || "").includes("application/json"))
    throw new Error("Ứng dụng bot chưa trả kết quả hợp lệ. Mở lại bot để tiếp tục.");
  const result = await response.json();
  if (result && result.ok === false)
    throw new Error(
      result.message || result.error || "Chưa hoàn tất thao tác.",
    );
  return result;
}

function appendText(parent, tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  parent.append(node);
  return node;
}

function renderCommand(result, output) {
  output.replaceChildren();
  output.classList.remove("chat-message--pending");
  output.removeAttribute("aria-busy");
  appendText(
    output,
    "p",
    typeof result === "string" ? result : result.message || "Đã nhận yêu cầu.",
  );
  const data = result.data || {};
  if (Array.isArray(data.commands)) {
    const list = document.createElement("ul");
    for (const command of data.commands) {
      const item = document.createElement("li");
      appendText(item, "strong", command.description);
      appendText(item, "p", "Ví dụ: " + (command.examples || []).join(" · "));
      list.append(item);
    }
    output.append(list);
  }
  if (Array.isArray(data.rows) && data.rows.length) {
    const wrapper = document.createElement("div");
    wrapper.className = "table-scroll";
    const table = document.createElement("table");
    const head = document.createElement("thead");
    const row = document.createElement("tr");
    for (const label of ["SKU", "Tên sản phẩm", "Vị trí", "On-hand Qty"])
      appendText(row, "th", label);
    head.append(row);
    table.append(head);
    const body = document.createElement("tbody");
    for (const item of data.rows) {
      const tr = document.createElement("tr");
      for (const value of [
        item.sku,
        item.name || "",
        item.location,
        item.quantity,
      ])
        appendText(tr, "td", String(value));
      body.append(tr);
    }
    table.append(body);
    wrapper.append(table);
    output.append(wrapper);
  }
  if (data.truncated)
    appendText(
      output,
      "p",
      `Hiển thị ${data.shown} trong tổng ${data.count} dòng.`,
    );
  if (data.trigger) {
    appendText(
      output,
      "p",
      data.trigger.enabled
        ? "Chế độ nhận lệnh: check gap · VNDB và VNDL."
        : "Chưa bật kiểm tra. Chạy cấu hình Google Sheets và SeaTalk.",
    );
  }
  scrollChat();
}

let lastJobsRender = null;
let lastWmsCheckRender = null;

function renderJobs(status) {
  const bot = status.bot || {};
  const jobs = Array.isArray(bot) ? bot : bot.jobs || [];
  const signature = JSON.stringify(jobs);
  if (signature === lastJobsRender) return;
  lastJobsRender = signature;
  const container = byId("jobs");
  container.replaceChildren();
  if (!jobs.length) {
    container.textContent = "Chưa có lượt kiểm tra.";
    return;
  }
  const labels = {
    pending: "Đang chờ",
    cancelled: "Đã hủy lịch cũ",
    expired: "Đã hết hiệu lực",
    running: "Đang kiểm tra",
    sent: "Đã gửi",
    error: "Cần kiểm tra",
  };
  for (const job of jobs) {
    const node = document.createElement("div");
    node.className = "job";
    const title = document.createElement("strong");
    title.textContent = `${job.site || ""} · ${labels[job.state] || job.state || ""}`;
    const detail = document.createElement("p");
    detail.textContent =
      job.detail ||
      (job.state === "pending"
        ? "Chờ đủ điều kiện WMS và cấu hình SeaTalk."
        : "");
    node.append(title, detail);
    if (job.report_file) {
      const button = appendText(node, "button", "Mở CSV");
      button.className = "quiet";
      button.addEventListener("click", () =>
        runAction("open_report", job.report_file),
      );
    }
    container.append(node);
  }
}

function syncWmsCheckButton() {
  byId("check-wms").disabled = busy || wmsCheckRunning || wmsLoginRunning;
  byId("login").disabled = busy || wmsLoginRunning;
  byId("setup-api").disabled = busy || wmsLoginRunning;
  byId("login").textContent = wmsLoginRunning ? 'Đang đăng nhập WMS…' : 'Đăng nhập WMS';
}

function renderWmsCheck(check) {
  const signature = JSON.stringify(check || null);
  wmsCheckRunning = Boolean(check && check.state === "running");
  syncWmsCheckButton();
  if (signature === lastWmsCheckRender) return;
  lastWmsCheckRender = signature;
  const output = byId("wms-check-result");
  output.replaceChildren();
  if (!check || check.state === "idle") {
    output.textContent =
      "Bấm Đăng nhập WMS để kết nối bằng tài khoản của bạn.";
    return;
  }
  appendText(
    output,
    "p",
    wmsCheckRunning
      ? "Đang kiểm tra API của phiên WMS hiện tại cho từng kho lần lượt…"
      : check.ok === true
        ? "API kiểm tra phiên WMS của cả hai kho đã đạt trong lần này."
        : "Kiểm tra WMS đã kết thúc; xem kết quả từng kho bên dưới.",
  );
  for (const result of Array.isArray(check.results) ? check.results : []) {
    if (!result || !["VNDB", "VNDL"].includes(result.site)) continue;
    const row = document.createElement("div");
    appendText(
      row,
      "strong",
      `${result.site}: ${result.ok === true ? "API kiểm tra phiên đạt" : "Cần kiểm tra"}`,
    );
    if (typeof result.detail === "string" && result.detail)
      appendText(row, "p", result.detail);
    output.append(row);
  }
  if (typeof check.note === "string" && check.note)
    appendText(output, "p", check.note);
  if (check.report_file === "wms-diagnostic.json")
    appendText(output, "p", "Kết quả chẩn đoán: data/wms-diagnostic.json");
  if (typeof check.build === "string" && check.build)
    appendText(output, "p", "Mã bản đang chạy: " + check.build);
}

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    const status = await call("status");
    setChatConnection(true);
    const chrome = status.connection;
    wmsLoginRunning = Boolean(chrome?.browser_open);
    byId("chrome-state").textContent = chrome && chrome.detail
      ? chrome.detail
      : "Bot gọi API WMS trực tiếp.";
    const sites = Object.entries(status.wms || {}).map(
      ([site, value]) =>
        `${site}: ${value.connected ? "Đã xác nhận phiên kho" : value.can_switch ? "Cookie sẵn sàng; sẽ xác nhận khi tra" : "Chưa kết nối"}`,
    );
    byId("wms-state").textContent = sites.join(" · ");
    const login = status.login;
    byId("wms-login-state").textContent = login
      ? [
          login.detail || "",
          login.hidden ? "" : "",
        ]
          .filter(Boolean)
          .join(" ")
      : "Bấm Đăng nhập WMS để kết nối hai kho bằng tài khoản của bạn.";
    const trigger = status.bot && status.bot.trigger;
    byId("trigger-state").textContent =
      trigger && trigger.enabled === false
        ? "Chưa bật kiểm tra. Chạy CAU_HINH_SHEET.bat và cấu hình SeaTalk."
        : "Gửi check gap để kiểm tra VNDB xong mới đến VNDL, nhận một báo cáo tổng hợp.";
    const inbound = status.seatalk_commands;
    byId("inbound-state").textContent =
      inbound && inbound.detail
        ? inbound.detail
        : "Cần cấu hình nhận lệnh SeaTalk. Giữ máy và bot đang mở để nhận lệnh.";
    renderWmsCheck(status.wms_check);
    renderJobs(status);
  } catch (error) {
    setChatConnection(false);
    showMessage(error.message, true);
  } finally {
    refreshing = false;
  }
}

async function runAction(method, ...args) {
  if (busy) return;
  if (method === "execute" && !(await setChatOpen(true))) return;
  if (busy) return;
  busy = true;
  let reply = null;
  if (method === "execute") {
    setSettingsOpen(false);
    appendChatMessage("user", args[0]);
    reply = appendChatMessage("assistant", "Đang xử lý yêu cầu…", true);
  }
  setActionBusy(true);
  showMessage(method === "execute" ? "" : "Đang thực hiện…");
  try {
    const result = await call(method, ...args);
    if (method === "check_wms") wmsCheckRunning = true;

    const messages = {
      open_report: "Đã mở báo cáo CSV.",
      check_wms: "Đã bắt đầu kiểm tra phiên WMS hiện tại.",
      hide_wms: "Đã quay lại bot.",
      login_wms: "Đang mở cửa sổ đăng nhập WMS.",
      logout_wms: "Đã đăng xuất WMS.",
      setup_api: "Đang mở cửa sổ đăng nhập WMS.",
    };
    if (method !== "execute") showMessage(result.message || messages[method] || "Đã hoàn tất.");
    if (reply && reply.isConnected) renderCommand(result, reply);
  } catch (error) {
    if (method !== "execute") showMessage(error.message, true);
    if (reply && reply.isConnected) {
      reply.replaceChildren();
      reply.classList.remove("chat-message--pending");
      reply.classList.add("chat-message--error");
      reply.removeAttribute("aria-busy");
      appendText(reply, "p", error.message);
      scrollChat();
    }
  } finally {
    busy = false;
    setActionBusy(false);
    refresh();
  }
}

byId("chat-launcher").addEventListener("click", () => setChatOpen(!chatOpen));
byId("chat-settings").addEventListener("click", () => setSettingsOpen(!chatSettingsOpen));
byId("chat-minimize").addEventListener("click", () => setChatOpen(false));
byId("chat-minimize").addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    setChatOpen(false);
  }
});
byId("open-workbench").addEventListener("click", async () => {
  const button = byId("open-workbench");
  button.disabled = true;
  try {
    await call("open_workbench");
    showMessage("Đã mở DEM Workspace.");
  } catch (error) {
    showMessage(error.message, true);
  } finally {
    button.disabled = false;
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && chatOpen && !event.isComposing) {
    event.preventDefault();
    if (chatSettingsOpen) setSettingsOpen(false);
    else setChatOpen(false);
  }
});
byId("login").textContent = 'Đăng nhập WMS';
byId("login").addEventListener("click", () => runAction("login_wms"));
byId("logout-wms").addEventListener("click", () => runAction("logout_wms"));
byId("hide-wms").addEventListener("click", () => setSettingsOpen(false));
byId("check-wms").addEventListener("click", () => runAction("check_wms"));
byId("setup-api").addEventListener("click", () => window.openWmsManual());
byId("quit-bot").addEventListener("click", async () => {
  byId("quit-bot").disabled = true;
  try {
    await call("quit_bot");
  } catch (error) {
    showMessage(error.message, true);
    byId("quit-bot").disabled = false;
  }
});
byId("refresh").addEventListener("click", refresh);
byId("command-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = byId("command").value.trim();
  if (text && !busy) {
    byId("command").value = "";
    runAction("execute", text);
  }
});
document.querySelectorAll("[data-command-template]").forEach((button) => {
  button.addEventListener("click", async () => {
    if (!chatOpen && !(await setChatOpen(true))) return;
    setSettingsOpen(false);
    byId("chat-command-library").open = false;
    const input = byId("command");
    input.value = button.dataset.commandTemplate;
    requestAnimationFrame(() => {
      if (chatOpen) {
        input.focus({ preventScroll: true });
        input.setSelectionRange(input.value.length, input.value.length);
      }
    });
  });
});
if (!qcWindow) {
  applyChatVisibility(true);
  window.addEventListener("bot-status-changed", refresh);
  refresh();
  setInterval(refresh, 5000);
}
