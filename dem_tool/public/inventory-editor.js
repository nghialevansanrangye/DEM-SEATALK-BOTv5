'use strict';

function locationPriorityClass(location) {
  return /^(VNDL|VNDB)-NRP-01-01-[123]-0[1-4]$/.test(location)
    ? 'nrp-primary'
    : /^(VNDL|VNDB)-NRP-01-01-1-10$/.test(location)
      ? 'nrp-secondary'
      : '';
}
function locationChoices(row, index) {
  const options = siteData().locationOptions?.[row.values[7]] || [];
  if (!options.length) return inputForCell(row.values[23], 23, index, 'editor');
  const current = String(row.values[23] || '');
  const extra =
    current && !options.some((item) => item.location === current)
      ? '<option selected value="' +
        escapeHtml(current) +
        '">' +
        escapeHtml(current) +
        ' (đang lưu)</option>'
      : '';
  return (
    '<select class="sheet-cell-control ' +
    locationPriorityClass(current) +
    '" data-field="23"><option value="">Chọn loc</option>' +
    extra +
    options
      .map(
        (item) =>
          '<option class="' +
          locationPriorityClass(item.location) +
          '" value="' +
          escapeHtml(item.location) +
          '" ' +
          (item.location === current ? 'selected' : '') +
          '>' +
          (locationPriorityClass(item.location) ? '★ ' : '') +
          escapeHtml(item.location) +
          ' · SL ' +
          escapeHtml(item.quantity) +
          '</option>',
      )
      .join('') +
    '</select><small class="nrp-legend">★ Loc NRP ưu tiên (màu xanh)</small>'
  );
}

function editorPreviewChange(e) {
  const el = e.target.closest('[data-field]');
  if (!el) return;
  const idx = Number(el.dataset.field);
  if (![3, 4, 7, 9, 10, 14, 15, 16, 21, 23, 24, 33].includes(idx)) return;
  const actual = siteData().scans[data.editing];
  if (!actual) return;
  const ghost = {
    raw: actual.raw,
    values: [...actual.values],
    matched: actual.matched,
    manualLocationId: actual.manualLocationId,
  };
  for (const control of $('editorFields').querySelectorAll('[data-field]'))
    ghost.values[Number(control.dataset.field)] = control.value;
  if (idx === 7) {
    lookupRowChange(ghost, idx);
  }
  if (idx === 15 || idx === 16) DEM_RULES.deriveRank(ghost.values, idx);
  if (idx === 23) {
    el.classList.remove('nrp-primary', 'nrp-secondary');
    const color = locationPriorityClass(el.value);
    if (color) el.classList.add(color);
    const option = (siteData().locationOptions?.[ghost.values[7]] || []).find(
      (item) => item.location === el.value,
    );
    if (option) ghost.values[9] = String(option.quantity);
    deriveGap(ghost);
  }
  if (idx === 9 || idx === 10) deriveGap(ghost);
  if (idx === 24) {
    el.dataset.userEdited = '1';
    ghost.manualLocationId = !!ghost.values[24].trim();
  }
  const groupField = $('editorFields').querySelector('.ib-group-field');
  if (groupField)
    groupField.hidden = !(
      data.activeSite === 'VNDB' && ghost.values[21] === 'Damage in IB process'
    );
  recalcY(ghost);
  const dependent = editorDependentColumns(idx);
  for (const j of dependent) {
    const control = $('editorFields').querySelector(`[data-field="${j}"]`);
    if (control && control.value !== String(ghost.values[j] ?? ''))
      control.value = ghost.values[j] ?? '';
  }
}

function editorDependentColumns(index) {
  if (index === 7) return [7, 6, 8, 9, 17, 23, 24, 27, 28, 29, 30];
  if (index === 9 || index === 10) return [11];
  if (index === 23) return [9, 11, 24];
  return [14, 16, 24];
}

async function makeScan(code) {
  const raw = String(code ?? '').trim();
  if (!raw) return;
  const site = data.activeSite;
  $('scanFeedback').textContent = 'Đang kiểm tra SKU và kho trên WMS…';
  let verifiedItem;
  try {
    verifiedItem = await verifyScanWarehouse(site, raw);
  } catch (e) {
    if (data.activeSite === site) {
      $('scanFeedback').textContent = 'Chưa thêm SKU: ' + e.message;
      toast(e.message, true);
    }
    return;
  }
  if (data.activeSite !== site) return;
  const siteActive = data.cellStatus[site]?.active?.id;
  if (!siteData().scans.length && siteActive) {
    try {
      await loadCellListRows(site, siteActive);
    } catch (e) {
      toast('Cell List chưa tải được: ' + e.message, true);
    }
    if (data.activeSite !== site) return;
  }
  const s = siteData(),
    item = verifiedItem,
    sku = String(item.sku);
  const onhand = s.onhandMap.get(clean(sku)) || [];
  const values = newBlankScanRow(s).values;
  values[7] = sku;
  applySourceMetadata(values, item, onhand);
  if (!s.scans.length) {
    s.cellListVersionId = siteActive || null;
  }
  const scan = { raw, values, matched: Boolean(item), manualLocationId: false };
  recalcY(scan);
  checkpoint();
  s.scans.push(scan);
  void loadSkuDetail(site, sku, scan);
  data.gridPage = Math.floor((s.scans.length - 1) / GRID_PAGE_SIZE);
  $('scanInput').value = '';
  $('scanFeedback').textContent = item
    ? `✓ Đã khớp SKU: ${sku}`
    : `Đã giữ mã quét ${raw} (không có SKU khớp trong dữ liệu hiện tại).`;
  if (!s.cellListVersionId)
    $('scanFeedback').textContent += ' Chưa tải Cell List: Y không tự tính.';
  updateSite();
  data.editorExpanded = false;
  openEditor(s.scans.length - 1);
  $('scanInput').focus();
}
function renderScans() {
  $('tableCount').textContent = compactNumber(siteData().scans.length) + ' dòng';
  const rows = siteData().scans,
    last = rows.at(-1);
  if (!last) {
    $('scanFeedback').textContent =
      'Sẵn sàng · Chưa có dòng kiểm kê. Quét mã hoặc nhập trực tiếp vào bảng.';
    $('cellAddress').textContent = '—';
    $('formulaInput').value = '';
    activeCell = null;
  } else {
    const sku = last.values[7];
    $('scanFeedback').textContent = sku
      ? last.matched
        ? `✓ Đã khớp SKU: ${sku}`
        : `Mã chưa khớp nguồn: ${sku}`
      : `${rows.length} dòng kiểm kê · Nhập SKU ở cột H để tra dữ liệu.`;
    if (!siteData().cellListVersionId)
      $('scanFeedback').textContent += ' · Chưa có Cell List để tính Y.';
  }
  renderSheetGrid();
  renderReviewTable();
}
function applyDerived(v, source = 15) {
  DEM_RULES.deriveRank(v, source);
}
const EDITOR_GROUPS = {
  inventory: [0, 7, 8, 9, 10, 23, 24],
  damage: [4, 15, 16, 14, 21, 22],
  handling: [1, 2, 3, 5],
  info: [6, 17, 27, 28, 29, 30],
};
const FIELD_LABELS = {
  0: 'Ngày kiểm kê',
  1: 'Thùng / Carton',
  2: 'Pallet',
  3: 'Tháng',
  4: 'Tình trạng hư hỏng',
  5: 'Kho',
  6: 'Purchase Type',
  7: 'Mã SKU',
  8: 'Tên sản phẩm',
  9: 'Tồn WMS',
  10: 'Số lượng thực tế',
  11: 'Chênh lệch',
  12: 'Giá nhập',
  13: 'Thành tiền',
  14: 'Giá trị còn lại (%)',
  15: 'Mức độ hư hỏng',
  16: 'Tỷ lệ hư hỏng',
  17: 'Phân loại ABC',
  18: 'Tỷ lệ bồi thường (%)',
  19: 'SN / Đơn hàng',
  20: 'Nguyên nhân',
  21: 'Chi tiết nguyên nhân',
  22: 'Vấn đề',
  23: 'Vị trí hiện tại (X)',
  24: 'Vị trí xử lý (Y)',
  25: 'RTS / Điều chỉnh',
  26: 'Ghi chú điều chỉnh',
  27: 'Mã nhà cung cấp',
  28: 'Tên nhà cung cấp',
  29: 'Shop ID',
  30: 'Ngành hàng',
  31: 'Task ID xuất kho',
  32: 'Lý do MP',
  33: 'Entity',
  34: 'Ghi chú',
  35: 'Quý',
  36: 'Trước / Sau xuất kho',
  37: 'Loại tái nhập',
  38: 'Mã Pallet',
  39: 'Trạng thái điều tra',
  40: 'Thời gian điều tra',
  41: 'Loại DEM',
  42: 'Thanh lý / Đền bù',
};
function editorDirty() {
  if (data.editing < 0 || !data.editorBaseline) return false;
  return [...$('editorFields').querySelectorAll('[data-field]')].some(
    (el) => el.value !== String(data.editorBaseline[Number(el.dataset.field)] ?? ''),
  );
}
function openEditor(idx) {
  const row = siteData().scans[idx];
  if (!row) return;
  if (data.editorRow === row && editorDirty()) return;
  if (
    data.editorRow !== row &&
    editorDirty() &&
    !confirm('Bỏ các thay đổi chưa lưu để mở sản phẩm khác?')
  )
    return;
  if (data.editorRow !== row) data.editorTab = 'inventory';
  siteData().reviewPage = Math.floor(idx / 100);
  data.editing = idx;
  data.editorRow = row;
  data.editorBaseline = [...row.values];
  $('editorSku').textContent =
    `${data.activeSite} · dòng ${idx + 1} · ${row.values[7] || 'Chưa có SKU'}`;
  renderDrawerProduct(row);
  void loadSkuDetail(data.activeSite, row.values[7], row);
  $('imageUploadStatus').textContent = 'Ảnh sản phẩm từ WMS.';
  $('editorFields').innerHTML = Object.entries(EDITOR_GROUPS)
    .map(
      ([group, columns]) =>
        `<div class="field-group" data-editor-group="${group}"><h3 class="field-group-title">${{ inventory: 'Kiểm kê', damage: 'Hư hỏng', handling: 'Xử lý', info: 'Thông tin hàng hóa' }[group]}</h3>${group === 'info' ? '<p class="api-note">Thông tin sản phẩm từ WMS và file tham chiếu tùy chọn.</p>' : ''}${columns
          .map((i) => {
            const col = colLetter(i),
              hint = data.sheetAutoColumns[col];
            const field = `<label class="editor-field ${fieldIsFormula(i) ? 'auto-field' : ''} field-${i}"><span>${escapeHtml(FIELD_LABELS[i] || data.headers[i])}<small>${col}</small></span>${i === 34 ? `<textarea class="sheet-cell-control" data-field="34" aria-label="Ghi chú">${escapeHtml(row.values[i])}</textarea>` : i === 23 ? locationChoices(row, idx) : inputForCell(row.values[i], i, idx, 'editor')}${hint ? `<small>${escapeHtml(hint)}</small>` : ''}</label>`;
            if (i === 21 && data.activeSite === 'VNDB') {
              const groupField = `<label class="editor-field ib-group-field" ${row.values[21] === 'Damage in IB process' ? '' : 'hidden'}><span>Nhóm IB</span><select class="sheet-cell-control" data-field="33"><option value="">Chọn nhóm</option>${row.values[33] && !['VNA', 'VNN', 'VNVL', 'VNS'].includes(row.values[33]) ? `<option selected value="${escapeHtml(row.values[33])}">${escapeHtml(row.values[33])}</option>` : ''}${['VNA', 'VNN', 'VNVL', 'VNS'].map((group) => `<option value="${group}" ${row.values[33] === group ? 'selected' : ''}>${group}</option>`).join('')}</select></label>`;
              return `<div class="vndb-reason-group">${field}${groupField}</div>`;
            }
            return field;
          })
          .join('')}</div>`,
    )
    .join('');
  $('editorBackdrop').classList.remove('hidden');
  document.querySelector('.review-layout')?.classList.add('drawer-open');
  applyEditorSize();
  switchEditorTab(data.editorTab);
  renderReviewTable();
  void refreshEditorLocations(data.activeSite, row);
}
async function refreshEditorLocations(site, row) {
  const sku = row.values[7];
  if (data.sites[site].locationOptions?.[sku]) return;
  try {
    await lookupWmsSku(site, sku);
    if (site !== data.activeSite || data.editorRow !== row || row.values[7] !== sku) return;
    const control = $('editorFields').querySelector('[data-field="23"]');
    const skuControl = $('editorFields').querySelector('[data-field="7"]');
    if (!control || (skuControl && skuControl.value !== sku)) return;
    const ghost = { values: [...row.values] };
    ghost.values[23] = control.value;
    control.outerHTML = locationChoices(ghost, data.editing);
  } catch (e) {
    toast('Chưa tải được loc của SKU: ' + e.message, true);
  }
}
function switchEditorTab(group) {
  if (!EDITOR_GROUPS[group]) return;
  data.editorTab = group;
  document.querySelectorAll('[data-editor-tab]').forEach((el) => {
    const active = el.dataset.editorTab === group;
    el.classList.toggle('active', active);
    el.setAttribute('aria-selected', String(active));
  });
  document
    .querySelectorAll('[data-editor-group]')
    .forEach((el) =>
      el.classList.toggle('hidden', !data.editorExpanded && el.dataset.editorGroup !== group),
    );
}
function applyEditorSize() {
  $('editorBackdrop').classList.toggle('expanded-editor', data.editorExpanded);
  $('expandEditor').textContent = data.editorExpanded ? 'Thu gọn' : 'Mở rộng toàn bộ';
  $('expandEditor').setAttribute('aria-expanded', String(data.editorExpanded));
  document
    .querySelectorAll('[data-editor-group]')
    .forEach((el) =>
      el.classList.toggle(
        'hidden',
        !data.editorExpanded && el.dataset.editorGroup !== data.editorTab,
      ),
    );
}
function closeEditor(force = false) {
  if (!force && editorDirty() && !confirm('Bỏ các thay đổi chưa lưu?')) return;
  data.editing = -1;
  data.editorRow = null;
  data.editorBaseline = null;
  $('editorBackdrop').classList.add('hidden');
  document.querySelector('.review-layout')?.classList.remove('drawer-open');
  renderReviewTable();
}
function saveEditor() {
  const row = siteData().scans[data.editing];
  if (!row) return;
  checkpoint();
  const previous = [...(data.editorBaseline || row.values)],
    values = [...row.values];
  for (const control of $('editorFields').querySelectorAll('[data-field]'))
    values[Number(control.dataset.field)] = control.value;
  const manuallyTouchedY =
    $('editorFields').querySelector('[data-field="24"]')?.dataset?.userEdited === '1';
  const skuChanged = values[7] !== previous[7];
  if (skuChanged) {
    row.values[7] = values[7];
    lookupRowChange(row, 7);
  }
  const changed = new Set();
  for (let i = 0; i < 43; i++) {
    if (values[i] !== previous[i]) {
      row.values[i] = values[i];
      changed.add(i);
    }
  }
  if (manuallyTouchedY) row.manualLocationId = !!row.values[24].trim();
  if (changed.has(15)) DEM_RULES.deriveRank(row.values, 15);
  else if (changed.has(16)) DEM_RULES.deriveRank(row.values, 16);
  if (skuChanged || [3, 4, 14, 15, 16, 21, 23, 24, 33].some((i) => changed.has(i))) recalcY(row);
  if (changed.has(9) || changed.has(10)) deriveGap(row);
  closeEditor(true);
  updateSite();
  toast('Đã lưu thay đổi sản phẩm.');
}
function deleteScan(idx) {
  if (data.editing >= 0 && !closeDrawerBeforeDelete()) return;
  checkpoint();
  siteData().scans.splice(idx, 1);
  updateSite();
}
function clearScans() {
  if (!siteData().scans.length) return;
  if (
    !confirm(
      `Xóa ${siteData().scans.length} dòng đang quét của ${data.activeSite}? Dữ liệu đã lưu trước đó không bị ảnh hưởng.`,
    )
  )
    return;
  checkpoint();
  closeEditor(true);
  siteData().scans = [];
  siteData().cellListVersionId = null;
  updateSite();
}
function exportCsv() {
  if (editorDirty()) saveEditor();
  if (!siteData().scans.length) {
    toast('Chưa có dữ liệu để xuất.', true);
    return;
  }
  downloadBlob(
    new Blob([csvText(rowsValues())], { type: 'text/csv;charset=utf-8' }),
    `DEM_${data.activeSite}_${Date.now()}.csv`,
  );
}
async function exportXlsx() {
  if (editorDirty()) saveEditor();
  if (!siteData().scans.length) {
    toast('Chưa có dữ liệu để xuất.', true);
    return;
  }
  try {
    await requestXlsx(rowsValues(), data.activeSite);
  } catch (e) {
    toast(e.message, true);
  }
}
async function copyTsv() {
  if (editorDirty()) saveEditor();
  const rows = rowsValues();
  if (!rows.length) {
    toast('Chưa có dữ liệu để sao chép.', true);
    return;
  }
  const text = rows
    .map((row) => row.map((v) => String(v ?? '').replace(/[\t\n\r]/g, ' ')).join('\t'))
    .join('\n');
  try {
    await navigator.clipboard.writeText(text);
    toast(`Đã sao chép ${rows.length} dòng × 43 cột. Dán vào Dame BF từ cột A.`);
  } catch (err) {
    toast('Trình duyệt từ chối clipboard. Dùng Xuất CSV hoặc XLSX.', true);
  }
}
