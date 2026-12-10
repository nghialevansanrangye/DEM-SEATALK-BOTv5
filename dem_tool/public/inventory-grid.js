'use strict';

const GRID_PAGE_SIZE = 50;
const SHEET_CALC_LETTERS = new Set([
  'G',
  'I',
  'J',
  'O',
  'Q',
  'R',
  'X',
  'Y',
  'AB',
  'AC',
  'AD',
  'AE',
]);
function currentWarehouseDropdowns() {
  return data.sheetDropdowns[data.activeSite] || {};
}
function fieldOptions(i) {
  return currentWarehouseDropdowns()[colLetter(i)] || null;
}
function fieldIsFormula(i) {
  return SHEET_CALC_LETTERS.has(colLetter(i));
}
function columnColor(i) {
  if (i <= 3) return 'first';
  if (i <= 7) return 'identity';
  if (i <= 13) return 'product';
  if (i <= 16) return 'damage';
  if (i <= 22) return 'detail';
  if (i <= 30) return 'warehouse';
  return 'final';
}
function inputForCell(value, i, rowIndex, kind) {
  const v = String(value ?? ''),
    options = fieldOptions(i),
    col = colLetter(i),
    auto = data.sheetAutoColumns[col] || '';
  const attrs = `data-field="${i}" ${kind === 'grid' ? `data-row="${rowIndex}"` : ''} aria-label="${escapeHtml(col + ' ' + data.headers[i])}" title="${escapeHtml(auto || data.headers[i])}"`;
  const fieldClass = fieldIsFormula(i) ? ' is-formula' : '';
  if (options) {
    const missing = v && !options.includes(v);
    return `<select class="sheet-cell-control${fieldClass}" ${attrs}><option value=""></option>${missing ? `<option value="${escapeHtml(v)}" selected>${escapeHtml(v)} (đã có)</option>` : ''}${options.map((o) => `<option value="${escapeHtml(o)}" ${o === v ? 'selected' : ''}>${escapeHtml(o)}</option>`).join('')}</select>`;
  }
  return `<input class="sheet-cell-control${fieldClass}" ${attrs} value="${escapeHtml(v)}" autocomplete="off" spellcheck="false" placeholder="${auto ? 'Tự điền / sửa được' : ''}">`;
}
function warehouseCycle() {
  const t = new Intl.DateTimeFormat('en-US', {
    timeZone: 'Asia/Ho_Chi_Minh',
    year: 'numeric',
    month: 'numeric',
  }).formatToParts(new Date());
  const year = Number(t.find((p) => p.type === 'year').value),
    month = Number(t.find((p) => p.type === 'month').value);
  return {
    year,
    month,
    tag: `T${month}.${String(year).slice(-2)}`,
    quarter: `Q${Math.ceil(month / 3)}.${year}`,
  };
}
function newBlankScanRow(s) {
  const values = Array(43).fill(''),
    c = warehouseCycle();
  values[0] = dayVN();
  values[2] = `${data.activeSite}-BF-${c.tag}`;
  values[3] = c.tag;
  values[5] = data.activeSite;
  values[15] = 'Critical（91%-100%）';
  DEM_RULES.deriveRank(values, 15);
  values[21] = 'Damage in TBS IV Process';
  values[35] = c.quarter;
  values[36] = 'Before Outbound';
  values[37] = '-';
  values[39] = 'Confirmed DEM';
  values[41] = 'Damaged';
  values[42] = 'Thanh lý';
  return { raw: '', values, matched: false, manualLocationId: false };
}
function lookupRowChange(row, index) {
  if (index !== 7) return;
  const s = siteData(),
    entered = String(row.values[7] ?? ''),
    item = findItem(s, entered);
  const sku = item ? String(item.sku) : entered;
  row.values[7] = sku;
  row.raw = entered;
  row.matched = Boolean(item);
  const onhand = s.onhandMap.get(clean(sku)) || [];
  for (const pos of [6, 8, 9, 17, 23, 27, 28, 29, 30]) row.values[pos] = '';
  applySourceMetadata(row.values, item, onhand);
  recalcY(row);
  void loadSkuDetail(data.activeSite, sku, row);
}
function updateCellOnRow(row, index, value) {
  row.values[index] = String(value ?? '');
  if (index === 24) {
    row.manualLocationId = !!String(value ?? '').trim();
    recalcY(row);
    return;
  }
  if (index === 7) lookupRowChange(row, index);
  if (index === 9 || index === 10) deriveGap(row);
  if (index === 15 || index === 16) applyDerived(row.values, index);
  if ([3, 4, 14, 15, 16, 21, 23, 33].includes(index)) recalcY(row);
}
function renderSheetGrid() {
  if ($('advancedSheet').open === false) return;
  const scans = siteData().scans,
    pages = Math.max(1, Math.ceil((scans.length + 1) / GRID_PAGE_SIZE));
  data.gridPage = Math.max(0, Math.min(data.gridPage, pages - 1));
  const start = data.gridPage * GRID_PAGE_SIZE,
    end = Math.min(scans.length, start + GRID_PAGE_SIZE);
  const visible = visibleColumns();
  const widths = columnWidth;
  const style = (i) => `data-col="${i}"`;
  const first = '<th class="row-corner">#</th>';
  $('sheetGridHead').innerHTML =
    `<tr class="col-letters">${first}${visible.map((i) => `<th ${style(i)} class="group-${columnColor(i)}">${colLetter(i)}</th>`).join('')}<th>Thao tác</th></tr><tr class="col-titles">${first}${visible.map((i) => `<th ${style(i)} title="${escapeHtml(data.headers[i])}">${escapeHtml(data.headers[i])}<span class="column-resize" data-resize="${i}"></span></th>`).join('')}<th>Sửa dòng</th></tr>`;
  const duplicates = duplicateMap(siteData()),
    rows = [];
  const displayEnd = Math.min(start + GRID_PAGE_SIZE, Math.max(end + 1, start + 15));
  for (let index = start; index < displayEnd; index++) {
    const row = scans[index],
      dup = row && (duplicates.get(clean(row.values[7])) || 0) > 1;
    rows.push(
      `<tr><th class="row-number" scope="row">${index + 2}</th>${visible.map((i) => `<td ${style(i)} class="${fieldIsFormula(i) ? 'computed' : ''} ${fieldOptions(i) ? 'dropdown' : ''} ${dup && i === 7 ? 'duplicate-sku' : ''}">${inputForCell(row?.values[i] || '', i, index, 'grid')}</td>`).join('')}<td class="grid-actions">${row ? `<button class="micro-btn" data-edit="${index}">Chi tiết</button><button class="micro-btn" data-qr="${index}">QR</button><button class="micro-btn remove" data-delete="${index}">Xóa</button>` : ''}</td></tr>`,
    );
  }
  $('sheetGridBody').innerHTML = rows.join('');
  for (const cell of $('sheetGrid').querySelectorAll('[data-col]')) {
    const w = widths(Number(cell.dataset.col)) + 'px';
    cell.style.width = w;
    cell.style.minWidth = w;
    cell.style.maxWidth = w;
  }
  applyFrozenColumns();
  $('gridPageInfo').textContent =
    `${scans.length} dòng dữ liệu · Trang ${data.gridPage + 1}/${pages} · ${visible.length}/43 cột`;
  $('gridPrev').disabled = data.gridPage <= 0;
  $('gridNext').disabled = data.gridPage >= pages - 1;
}
function refreshSheetWithoutLosingFocus() {
  // Let browser complete the native cell change before rebuilding the table.
  setTimeout(() => {
    const focus = document.activeElement;
    const focusRow = focus?.dataset?.row,
      focusField = focus?.dataset?.field;
    const start = focus instanceof HTMLInputElement ? focus.selectionStart : null;
    updateSite();
    if (focusRow !== undefined && focusField !== undefined) {
      const next = $('sheetGridBody').querySelector(
        `[data-row="${focusRow}"][data-field="${focusField}"]`,
      );
      if (next) {
        next.focus({ preventScroll: true });
        if (start !== null)
          try {
            next.setSelectionRange(start, start);
          } catch (_) {}
      }
    }
  }, 0);
}
function gridChange(e) {
  const el = e.target.closest('[data-row][data-field]');
  if (!el) return;
  const index = Number(el.dataset.row),
    previous = siteData().scans[index]?.values[Number(el.dataset.field)] || '';
  if (previous === el.value) return;
  checkpoint();
  ensureRow(index);
  const row = siteData().scans[index];
  updateCellOnRow(row, Number(el.dataset.field), el.value);
  refreshSheetWithoutLosingFocus();
}
function gridPaste(e) {
  const el = e.target.closest('[data-row][data-field]');
  if (!el) return;
  const text = e.clipboardData?.getData('text/plain') || '';
  if (!/[\t\r\n]/.test(text)) return;
  e.preventDefault();
  checkpoint();
  const startRow = Number(el.dataset.row),
    startCol = Number(el.dataset.field);
  const lines = text
    .replace(/\r/g, '')
    .replace(/\n$/, '')
    .split('\n')
    .map((line) => line.split('\t'));
  const s = siteData();
  let n = 0;
  if (startRow + lines.length > 20000) {
    toast('Giới hạn 20.000 dòng kiểm kê.', true);
    return;
  }
  if (!s.scans.length) {
    s.cellListVersionId = data.cellStatus[data.activeSite]?.active?.id || null;
    if (s.cellListVersionId && !data.cellGrids.has(s.cellListVersionId)) {
      const site = data.activeSite;
      loadCellListRows(site, s.cellListVersionId)
        .then(() => {
          recalcAllY(site);
          if (site === data.activeSite) updateSite();
        })
        .catch((e) => toast(e.message, true));
    }
  }
  for (let r = 0; r < lines.length; r++) {
    const index = startRow + r;
    while (s.scans.length <= index) s.scans.push(newBlankScanRow(s));
    const row = s.scans[index],
      cells = [];
    const columns =
      lines[r].length === 43 && startCol === 0
        ? data.headers.map((_, i) => i)
        : visibleColumns().slice(visibleColumns().indexOf(startCol));
    for (let c = 0; c < lines[r].length && c < columns.length; c++) {
      cells.push([columns[c], String(lines[r][c])]);
      n++;
    }
    // Resolve scanned H first; then restore explicitly pasted columns so that
    // a full 43-column paste never loses its original values.
    const sku = cells.find((pair) => pair[0] === 7);
    if (sku) updateCellOnRow(row, 7, sku[1]);
    for (const [col, value] of cells) if (col !== 7) row.values[col] = value;
    if (cells.some((x) => x[0] === 15)) DEM_RULES.deriveRank(row.values, 15);
    else if (cells.some((x) => x[0] === 16)) DEM_RULES.deriveRank(row.values, 16);
    const y = cells.find((x) => x[0] === 24);
    if (y) row.manualLocationId = !!y[1].trim();
    recalcY(row);
  }
  data.gridPage = Math.floor(startRow / GRID_PAGE_SIZE);
  refreshSheetWithoutLosingFocus();
  toast(`Đã dán ${n} ô. Kiểm tra lại trước khi lưu.`);
}
function gridKeydown(e) {
  const el = e.target.closest('[data-row][data-field]');
  if (!el) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
    e.preventDefault();
    undoSheet(e.shiftKey);
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'y') {
    e.preventDefault();
    undoSheet(true);
    return;
  }
  const r = Number(el.dataset.row),
    c = Number(el.dataset.field);
  let nr = r,
    nc = c;
  if (e.key === 'Enter') nr += e.shiftKey ? -1 : 1;
  else if (e.key === 'Tab') {
    const cols = [...$('sheetGridBody').querySelector('tr').querySelectorAll('[data-field]')].map(
      (x) => Number(x.dataset.field),
    );
    const pos = cols.indexOf(c) + (e.shiftKey ? -1 : 1);
    if (pos < 0) {
      nr--;
      nc = cols[cols.length - 1];
    } else if (pos >= cols.length) {
      nr++;
      nc = cols[0];
    } else nc = cols[pos];
  } else if (el.tagName === 'INPUT' && ['ArrowUp', 'ArrowDown'].includes(e.key))
    nr += e.key === 'ArrowUp' ? -1 : 1;
  else return;
  e.preventDefault();
  el.dispatchEvent(new Event('change', { bubbles: true }));
  setTimeout(() => focusCell(Math.max(0, nr), nc), 10);
}
