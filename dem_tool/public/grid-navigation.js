'use strict';

const columnWidths = {};
const DEFAULT_COLUMN_WIDTHS = {
  0: 112,
  1: 100,
  2: 165,
  3: 92,
  4: 150,
  5: 76,
  6: 125,
  7: 190,
  8: 300,
  9: 94,
  10: 96,
  11: 84,
  12: 100,
  13: 110,
  14: 110,
  15: 175,
  16: 110,
  17: 90,
  18: 135,
  23: 235,
  24: 220,
  27: 120,
  28: 200,
  29: 100,
  30: 180,
  33: 100,
  39: 180,
  41: 110,
  42: 150,
};
function columnWidth(i) {
  return columnWidths[i] || DEFAULT_COLUMN_WIDTHS[i] || 165;
}
function visibleColumns() {
  return data.headers
    .map((_, i) => i)
    .filter(
      (i) => $('columnPreset').value !== 'core' || DEM_RULES.commonInventoryColumns.includes(i),
    );
}
function applyFrozenColumns() {
  for (const col of [7, 8])
    for (const cell of $('sheetGrid').querySelectorAll(`[data-col="${col}"]`)) {
      cell.classList.add('frozen-identity');
      cell.style.left = (col === 7 ? 44 : 44 + columnWidth(7)) + 'px';
    }
}
let activeCell = null,
  findCursor = -1;
function setConnection(ok) {
  const state = $('serverState'),
    alert = $('connectionAlert');
  if (!state || !alert) return;
  state.textContent = ok ? 'DEM đã sẵn sàng' : 'Mất kết nối';
  state.classList.toggle('off', !ok);
  alert.classList.toggle('hidden', ok);
  if (!ok)
    alert.textContent =
      'Mất kết nối dịch vụ nội bộ DEM. Giữ cửa sổ này mở khi nháp chưa lưu; thử lưu lại trước khi khởi động lại ứng dụng.';
}
function checkpoint() {
  const s = siteData();
  s.undo.push(JSON.stringify({ scans: s.scans, version: s.cellListVersionId }));
  if (s.undo.length > 30) s.undo.shift();
  s.redo = [];
}
function undoSheet(redo) {
  if (editorDirty() && !confirm('Bỏ sửa chưa lưu để hoàn tác?')) return;
  closeEditor(true);
  const s = siteData(),
    from = redo ? s.redo : s.undo,
    to = redo ? s.undo : s.redo;
  if (!from.length) return;
  to.push(JSON.stringify({ scans: s.scans, version: s.cellListVersionId }));
  const prev = JSON.parse(from.pop());
  s.scans = prev.scans;
  s.cellListVersionId = prev.version;
  activeCell = null;
  updateSite();
  toast(redo ? 'Đã làm lại.' : 'Đã hoàn tác.');
}
function ensureRow(index) {
  const s = siteData();
  if (index >= 20000) throw new Error('Giới hạn 20.000 dòng.');
  if (!s.scans.length) s.cellListVersionId = data.cellStatus[data.activeSite]?.active?.id || null;
  while (s.scans.length <= index) s.scans.push(newBlankScanRow(s));
}
function focusCell(row, col) {
  data.gridPage = Math.floor(row / GRID_PAGE_SIZE);
  renderSheetGrid();
  const el = $('sheetGridBody').querySelector(`[data-row="${row}"][data-field="${col}"]`);
  if (el) {
    el.focus();
    el.select?.();
  }
}
function addBlankRow() {
  if (editorDirty() && !confirm('Bỏ thay đổi chưa lưu để thêm dòng?')) return;
  closeEditor(true);
  checkpoint();
  const index = siteData().scans.length;
  ensureRow(index);
  updateSite();
  openEditor(index);
  $('editorFields').querySelector('[data-field="7"]')?.focus();
}
function selectCell(e) {
  const el = e.target.closest('[data-row][data-field]');
  if (!el) return;
  activeCell = {
    site: data.activeSite,
    row: Number(el.dataset.row),
    col: Number(el.dataset.field),
  };
  $('cellAddress').textContent = colLetter(activeCell.col) + (activeCell.row + 2);
  $('formulaInput').value = el.value;
  $('cellHint').textContent =
    data.sheetAutoColumns[colLetter(activeCell.col)] || data.headers[activeCell.col];
  document
    .querySelectorAll('.active-cell,.active-row')
    .forEach((x) => x.classList.remove('active-cell', 'active-row'));
  el.closest('td').classList.add('active-cell');
  el.closest('tr').querySelector('.row-number').classList.add('active-row');
}
function commitFormula() {
  if (!activeCell || activeCell.site !== data.activeSite) return;
  const { row, col } = activeCell,
    value = $('formulaInput').value;
  if ((siteData().scans[row]?.values[col] || '') === value) return;
  checkpoint();
  ensureRow(row);
  updateCellOnRow(siteData().scans[row], col, value);
  updateSite();
  focusCell(row, col);
}
function findNextRow() {
  const term = clean($('findSku').value);
  if (!term) return;
  const rows = siteData().scans;
  for (let n = 1; n <= rows.length; n++) {
    const index = (findCursor + n) % rows.length;
    if (rows[index].values.some((v) => clean(v).includes(term))) {
      findCursor = index;
      openEditor(index);
      $('reviewTableBody')
        .querySelector(`[data-review-row="${index}"]`)
        ?.scrollIntoView({ block: 'nearest' });
      return;
    }
  }
  toast('Không có dòng khớp trong bảng kiểm kê.', true);
}
function startResize(e) {
  const handle = e.target.closest('[data-resize]');
  if (!handle) return;
  e.preventDefault();
  const col = Number(handle.dataset.resize),
    x = e.clientX,
    width = handle.parentElement.offsetWidth;
  const move = (ev) => {
    const next = Math.max(75, Math.min(600, width + ev.clientX - x));
    columnWidths[col] = next;
    const pos = [...handle.parentElement.parentElement.children].indexOf(handle.parentElement);
    for (const row of $('sheetGrid').rows) {
      const cell = row.cells[pos];
      if (cell)
        for (const name of ['width', 'minWidth', 'maxWidth']) cell.style[name] = next + 'px';
    }
    applyFrozenColumns();
  };
  const stop = () => {
    document.removeEventListener('pointermove', move);
    document.removeEventListener('pointerup', stop);
  };
  document.addEventListener('pointermove', move);
  document.addEventListener('pointerup', stop);
}
