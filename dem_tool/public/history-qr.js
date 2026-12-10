'use strict';

async function saveHistory() {
  if (editorDirty()) {
    toast('Hãy bấm Lưu thay đổi trong khung sản phẩm trước khi lưu phiên.', true);
    return;
  }
  const s = siteData();
  if (!s.scans.length) {
    toast('Chưa có dòng nào để lưu.', true);
    return;
  }
  const selected = data.activeSite;
  if (s.saving) return;
  s.saving = true;
  const defaultName = `${selected} - ${dateVN()}`,
    title = defaultName;
  $('saveButton').disabled = true;
  try {
    const snapshot = JSON.stringify(s.scans);
    s.saveKeys = s.saveKeys || new Map();
    if (!s.saveKeys.has(snapshot))
      s.saveKeys.set(
        snapshot,
        typeof crypto !== 'undefined' && crypto.randomUUID
          ? crypto.randomUUID()
          : Date.now().toString(36) + '-' + Math.random().toString(36).slice(2) + '-save',
      );
    const payload = {
      site: selected,
      title,
      headers: data.headers,
      rows: s.scans.map((r) => r.values),
      cell_list_version_id: s.cellListVersionId,
      monthly_ledger: true,
      save_key: s.saveKeys.get(snapshot),
    };
    const result = await apiJson('/api/history', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const unchanged = JSON.stringify(s.scans) === snapshot;
    if (unchanged) {
      if (selected === data.activeSite) closeEditor(true);
      s.scans = [];
      s.cellListVersionId = null;
      s.undo = [];
      s.redo = [];
    }
    updateSite();
    clearTimeout(data.draftTimers[selected]);
    await persistDraft(selected, ++data.draftSeq[selected]);
    toast(
      `Đã lưu ${result.row_count} dòng vào sổ tháng ${selected}.` +
        (unchanged ? '' : ' Giữ lại bảng đang sửa vì có thay đổi trong lúc lưu.'),
    );
  } catch (err) {
    toast(err.message, true);
  } finally {
    s.saving = false;
    $('saveButton').disabled = false;
  }
}
async function loadHistory() {
  const site = data.activeSite;
  $('historyList').innerHTML = '<div class="empty"><p>Đang tải lịch sử...</p></div>';
  try {
    const result = await apiJson('/api/history?site=' + site);
    if (site !== data.activeSite) return;
    $('historyList').innerHTML = result.items.length
      ? result.items
          .map(
            (item) => `
      <div class="history-item"><div><strong>${escapeHtml(item.title)}</strong><small>${escapeHtml(new Date(item.created).toLocaleString('vi-VN'))} · ${item.row_count} dòng · ${site} · Cell List: ${escapeHtml(item.cell_list_version_id?.slice(0, 8) || 'chưa gắn')}</small></div><div><button class="btn outline" data-history="${escapeHtml(item.id)}">Tải Excel</button></div></div>`,
          )
          .join('')
      : '<div class="empty"><h3>Chưa có phiên lưu</h3><p>Lưu phiên từ màn hình quét để tạo lịch sử.</p></div>';
  } catch (e) {
    $('historyList').textContent = e.message;
  }
}
function closeQR() {
  if (data.qrUrl) URL.revokeObjectURL(data.qrUrl);
  data.qrUrl = null;
  $('qrBackdrop').classList.add('hidden');
}
async function drawQR() {
  const row = siteData().scans[data.qrRow];
  if (!row) {
    closeQR();
    return;
  }
  const loc = SCAN_ORDER[data.qrPos],
    v = String(row.values[loc.col] || '');
  $('qrTitle').textContent = `Cột ${loc.label} · dòng ${data.qrRow + 2}`;
  $('qrValue').textContent = v || '(ô trống)';
  $('qrPosition').textContent = `${loc.label}${data.qrRow + 2} · bấm Tiếp để chuyển X → H → Y`;
  $('qrGraphic').textContent = v ? 'Đang tạo QR...' : 'Ô trống';
  if (data.qrUrl) URL.revokeObjectURL(data.qrUrl);
  data.qrUrl = null;
  if (!v) return;
  try {
    const response = await fetch('/api/qr', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: v }),
    });
    if (!response.ok) {
      const err = await response.json();
      throw Error(err.error || 'Không tạo được QR');
    }
    const url = URL.createObjectURL(await response.blob());
    data.qrUrl = url;
    const img = document.createElement('img');
    img.src = url;
    img.alt = 'Mã QR cho ' + loc.label + ' của dòng ' + (data.qrRow + 2);
    $('qrGraphic').replaceChildren(img);
  } catch (e) {
    $('qrGraphic').textContent = 'QR chưa khả dụng. ' + e.message;
  }
}
function openQR(idx) {
  data.qrRow = idx;
  data.qrPos = 0;
  $('qrBackdrop').classList.remove('hidden');
  drawQR();
}
function moveQR(delta) {
  const max = siteData().scans.length * SCAN_ORDER.length;
  if (!max) return;
  let linear = data.qrRow * 3 + data.qrPos + delta;
  linear = (linear + max) % max;
  data.qrRow = Math.floor(linear / 3);
  data.qrPos = linear % 3;
  drawQR();
}
