'use strict';

function currentCellPeriod() {
  return $('cellPeriod').value || new Date().toISOString().slice(0, 7);
}
function renderCellList() {
  const site = data.activeSite,
    state = data.cellStatus[site];
  const status = $('cellListStatus'),
    box = $('cellListVersions');
  if (!state) {
    status.textContent = 'Chưa lấy trạng thái Cell List.';
    box.replaceChildren();
    return;
  }
  const active = state.active;
  status.textContent = active
    ? `Đang áp dụng ${site} · ${active.period} · ${active.row_count} dòng × ${active.col_count} cột · bản ${active.digest} (kích hoạt ${new Date(active.activated).toLocaleString('vi-VN')}).`
    : `Chưa kích hoạt Cell List cho ${site}. Không thể bảo đảm cột Y Location_id giống Google Sheets.`;
  box.innerHTML =
    `<p>Bạn chỉ cần tải file Excel mới lên để cập nhật. Các phiên bản cũ vẫn lưu để có thể khôi phục.</p>` +
    state.versions
      .map(
        (x) =>
          `<div class="history-item"><div><strong>${escapeHtml(x.period)} · ${escapeHtml(x.digest)}</strong>` +
          `<small>${x.row_count} dòng × ${x.col_count} cột · ${escapeHtml(x.source_tab)} · ${escapeHtml(new Date(x.created).toLocaleString('vi-VN'))}` +
          `${x.is_active ? ' · ĐANG ÁP DỤNG' : ' · ĐÃ LƯU'}</small></div>` +
          `<div>${x.is_active ? '' : '<button class="btn outline" data-activate="' + escapeHtml(x.id) + '">Kích hoạt</button>'}</div></div>`,
      )
      .join('');
}
async function loadCellListStatus(site = data.activeSite) {
  try {
    const result = await apiJson('/api/cell-list?site=' + site);
    data.cellStatus[site] = result;
    const pinned = data.sites[site].cellListVersionId || result.active?.id;
    if (pinned) {
      await loadCellListRows(site, pinned);
      recalcAllY(site);
      if (site === data.activeSite) updateSite();
    }
    if (site === data.activeSite) renderCellList();
  } catch (e) {
    if (site === data.activeSite)
      $('cellListStatus').textContent = 'Lỗi đọc Cell List: ' + e.message;
  }
}
async function uploadCellList() {
  const site = data.activeSite,
    period = currentCellPeriod(),
    file = $('cellFile').files?.[0];
  if (!file) {
    toast('Hãy chọn file Excel Cell List mới trước.', true);
    return;
  }
  if (!file.name.toLowerCase().endsWith('.xlsx')) {
    toast('File phải có định dạng .xlsx.', true);
    return;
  }
  if (file.size > 20 * 1024 * 1024) {
    toast('File Excel vượt 20 MB.', true);
    return;
  }
  if (!period) {
    toast('Chọn tháng áp dụng trước.', true);
    return;
  }
  if (siteData().scans.length) {
    toast('Bạn đang quét DEM chưa lưu. Hãy lưu phiên trước khi đổi Cell List.', true);
    return;
  }
  const button = $('cellUploadButton');
  button.disabled = true;
  button.textContent = 'Đang kiểm tra file...';
  try {
    const url =
      '/api/cell-list/upload?' + new URLSearchParams({ site, period, filename: file.name });
    const result = await apiJson(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      },
      body: file,
    });
    data.cellStatus[site] = result.summary;
    data.sites[site].cellListVersionId = result.version_id;
    await loadCellListRows(site, result.version_id);
    if (data.activeSite === site) renderCellList();
    $('cellFile').value = '';
    toast(
      `Đã áp dụng Cell List ${site} · ${period} (${result.row_count} dòng × ${result.col_count} cột).`,
    );
  } catch (e) {
    $('cellListStatus').textContent = 'Tải Cell List thất bại: ' + e.message;
    toast('Tải Cell List thất bại: ' + e.message, true);
  } finally {
    button.disabled = false;
    button.textContent = 'Tải lên & áp dụng';
  }
}
async function activateCellList(versionId) {
  const site = data.activeSite;
  if (siteData().scans.length) {
    toast('Đang có phiên DEM chưa lưu; hãy lưu phiên trước khi kích hoạt Cell List mới.', true);
    return;
  }
  if (!confirm('Kích hoạt bản Cell List mới cho các phiên DEM tiếp theo của ' + site + '?')) return;
  try {
    const result = await apiJson('/api/cell-list/activate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ site, version_id: versionId }),
    });
    if (!result) return;
    data.cellStatus[site] = result.summary;
    data.sites[site].cellListVersionId = versionId;
    await loadCellListRows(site, versionId);
    renderCellList();
    toast('Đã kích hoạt Cell List mới cho ' + site + '.');
  } catch (e) {
    toast(e.message, true);
  }
}
