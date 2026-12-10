'use strict';
const monthlyLedger = { VNDL: newLedgerState(), VNDB: newLedgerState() };
function newLedgerState() {
  return {
    period: new Intl.DateTimeFormat('sv-SE', {
      timeZone: 'Asia/Ho_Chi_Minh',
      year: 'numeric',
      month: '2-digit',
    }).format(new Date()),
    term: '',
    page: 0,
    result: null,
    seq: 0,
    editing: null,
    deleting: null,
    deleteBusy: false,
    saveBusy: false,
  };
}
let ledgerFilterTimer;
async function loadMonthlyLedger() {
  const site = data.activeSite,
    s = monthlyLedger[site];
  if (s.editing || s.saveBusy) return;
  const seq = ++s.seq;
  s.result = null;
  s.editing = null;
  s.deleting = null;
  $('ledgerDeleteConfirm').classList.add('hidden');
  renderMonthlyLedger();
  $('ledgerStatus').textContent = 'Đang tải sổ…';
  try {
    const r = await apiJson(
      '/api/monthly-ledger?' +
        new URLSearchParams({ site, period: s.period, term: s.term, page: s.page }),
    );
    if (seq !== s.seq) return;
    if (r.site !== site || r.period !== s.period) throw Error('Sổ trả về không khớp kho/tháng');
    s.result = r;
    s.page = r.page;
    if (site === data.activeSite) {
      renderMonthlyLedger();
      if (r.api_version !== 2)
        $('ledgerStatus').textContent =
          'Các thành phần ứng dụng chưa cùng phiên bản. Lưu công việc, đóng DEM rồi mở lại bằng MO_DEM.bat từ thư mục bản mới.';
    }
  } catch (e) {
    if (seq === s.seq && site === data.activeSite)
      $('ledgerStatus').textContent = 'Chưa tải được sổ: ' + e.message;
  }
}
function renderMonthlyLedger() {
  const s = monthlyLedger[data.activeSite],
    r = s.result;
  $('ledgerSite').textContent = data.activeSite;
  $('ledgerPeriod').value = s.period;
  $('ledgerTerm').value = s.term;
  $('ledgerNotesForm').classList.add('hidden');
  $('ledgerExport').disabled = !r;
  $('ledgerRows').innerHTML = r
    ? r.items
        .map((item, i) => {
          const v = item.values;
          return `<tr>${[0, 7, 8, 10, 4, 20, 21, 34].map((c) => `<td title="${escapeHtml(v[c])}">${escapeHtml(v[c])}</td>`).join('')}<td><button class="btn outline" data-ledger-edit="${i}">Sửa</button> <button class="btn outline danger-text" data-ledger-delete="${i}">Xóa</button></td></tr>`;
        })
        .join('') || '<tr><td colspan="9" class="empty">Tháng này chưa có dữ liệu khớp.</td></tr>'
    : '';
  $('ledgerCount').textContent = r ? `${r.total} dòng · ${r.page + 1}/${r.pages}` : '';
  $('ledgerPages').innerHTML = r
    ? Array.from(
        { length: r.pages },
        (_, i) =>
          `<button class="${i === r.page ? 'active' : ''}" data-ledger-page="${i}" ${i === r.page ? 'aria-current="page"' : ''}>${i + 1}</button>`,
      ).join('')
    : '';
  $('ledgerStatus').textContent = r
    ? `${data.activeSite} · ${s.period}${r.invalid_date ? ' · ' + r.invalid_date + ' dòng lịch sử thiếu/sai ngày, chưa xếp tháng' : ''}`
    : '';
}
$('ledgerPeriod').addEventListener('change', () => {
  const s = monthlyLedger[data.activeSite];
  if (s.saveBusy) return;
  s.editing = null;
  s.period = $('ledgerPeriod').value;
  s.page = 0;
  void loadMonthlyLedger();
});
$('ledgerTerm').addEventListener('input', () => {
  const s = monthlyLedger[data.activeSite];
  if (s.saveBusy) return;
  s.editing = null;
  s.term = $('ledgerTerm').value;
  s.page = 0;
  clearTimeout(ledgerFilterTimer);
  ledgerFilterTimer = setTimeout(loadMonthlyLedger, 250);
});
$('ledgerRefresh').addEventListener('click', () => {
  const s = monthlyLedger[data.activeSite];
  if (s.saveBusy) return;
  if (s.editing) {
    $('ledgerEditMessage').textContent = 'Đóng khung sửa trước khi làm mới sổ.';
    return;
  }
  void loadMonthlyLedger();
});
$('ledgerPages').addEventListener('click', (e) => {
  const b = e.target.closest('[data-ledger-page]');
  if (b) {
    if (monthlyLedger[data.activeSite].saveBusy) return;
    monthlyLedger[data.activeSite].editing = null;
    monthlyLedger[data.activeSite].page = Number(b.dataset.ledgerPage);
    void loadMonthlyLedger();
  }
});
const ledgerEditColumns = [...DEM_RULES.commonInventoryColumns, 20, 34];
$('ledgerRows').addEventListener('click', async (e) => {
  const del = e.target.closest('[data-ledger-delete]'),
    edit = e.target.closest('[data-ledger-edit]');
  if (!del && !edit) return;
  const site = data.activeSite,
    s = monthlyLedger[site],
    item = s.result?.items[Number(del ? del.dataset.ledgerDelete : edit.dataset.ledgerEdit)];
  if (!item) return;
  if (del) {
    if (s.deleteBusy) return;
    s.deleting = item;
    $('ledgerDeleteText').textContent =
      'Xóa SKU ' + item.values[7] + ' · ' + item.values[0] + ' khỏi sổ ' + site + '?';
    $('ledgerDeleteError').textContent = '';
    $('ledgerDeleteConfirm').classList.remove('hidden');
    $('ledgerDeleteConfirm').scrollIntoView({ block: 'nearest' });
    return;
  }
  s.editing = item;
  $('ledgerEditMessage').textContent = '';
  $('ledgerNoteTitle').textContent = 'Sửa kiểm kê · ' + item.values[7];
  $('ledgerEditFields').innerHTML = ledgerEditColumns
    .map((col) => {
      const current = String(item.values[col] ?? ''),
        options = data.sheetDropdowns[site]?.[colLetter(col)] || [];
      let input;
      if (options.length) {
        const values = [...new Set(['', ...options, current])];
        input = `<select data-ledger-col="${col}">${values.map((v) => `<option value="${escapeHtml(v)}" ${v === current ? 'selected' : ''}>${escapeHtml(v || '—')}</option>`).join('')}</select>`;
      } else
        input = `<input data-ledger-col="${col}" value="${escapeHtml(current)}" maxlength="4000" ${col === 0 ? 'placeholder="dd/mm/yyyy"' : ''} ${[9, 10].includes(col) ? 'inputmode="decimal"' : ''}>`;
      return `<label>${colLetter(col)} · ${escapeHtml(data.headers[col])}${input}</label>`;
    })
    .join('');
  $('ledgerNotesForm').classList.remove('hidden');
  $('ledgerNotesForm').scrollIntoView({ block: 'nearest' });
});
$('ledgerCancelNotes').addEventListener('click', () => {
  const s = monthlyLedger[data.activeSite];
  if (s.saveBusy) return;
  s.editing = null;
  $('ledgerNotesForm').classList.add('hidden');
  void loadMonthlyLedger();
});
async function saveMonthlyLedgerRow(e) {
  e?.preventDefault();
  const site = data.activeSite,
    s = monthlyLedger[site],
    item = s.editing;
  if (s.saveBusy) return;
  if (!item) {
    $('ledgerEditMessage').textContent =
      'Dòng đang sửa đã hết hiệu lực. Bấm Sửa lại dòng trong sổ.';
    return;
  }
  const changes = {};
  for (const input of $('ledgerEditFields').querySelectorAll('[data-ledger-col]')) {
    const col = Number(input.dataset.ledgerCol);
    if (input.value !== String(item.values[col] ?? '')) changes[data.headers[col]] = input.value;
  }
  if (!Object.keys(changes).length) {
    $('ledgerEditMessage').textContent = 'Chưa có ô nào thay đổi.';
    return;
  }
  s.saveBusy = true;
  $('ledgerSaveNotes').disabled = true;
  $('ledgerEditMessage').textContent = 'Đang lưu vào SQLite…';
  try {
    const result = await apiJson('/api/monthly-ledger/row', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        site,
        session_id: item.session_id,
        row_index: item.row_index,
        revision: item.revision,
        changes,
      }),
    });
    if (result.saved !== true || !result.revision)
      throw Error(
        'Ứng dụng chưa xác nhận lưu. Giữ nội dung đang sửa, kiểm tra sổ rồi mở lại DEM bằng bản cập nhật mới.',
      );
    item.revision = result.revision;
    if (Array.isArray(result.values)) item.values = result.values;
    else
      for (const [name, value] of Object.entries(changes))
        item.values[data.headers.indexOf(name)] = value;
    // Commit succeeded: close only the editor, then reload the authoritative monthly table.
    s.editing = null;
    s.saveBusy = false;
    if (site === data.activeSite) {
      $('ledgerNotesForm').classList.add('hidden');
      await loadMonthlyLedger();
      if (s.result)
        $('ledgerStatus').textContent =
          'Đã lưu và cập nhật sổ tháng.' + (changes.Day ? ' Dòng được xếp theo ngày Day mới.' : '');
      $('ledgerRows').scrollIntoView({ block: 'nearest' });
    }
  } catch (err) {
    $('ledgerEditMessage').textContent = 'Không lưu được: ' + err.message;
    $('ledgerStatus').textContent = 'Lưu chưa thành công. Nội dung đang nhập vẫn được giữ.';
  } finally {
    s.saveBusy = false;
    $('ledgerSaveNotes').disabled = false;
  }
}
$('ledgerNotesForm').addEventListener('submit', saveMonthlyLedgerRow);
$('ledgerSaveNotes').addEventListener('click', saveMonthlyLedgerRow);
$('ledgerExport').addEventListener('click', async () => {
  const site = data.activeSite,
    s = monthlyLedger[site];
  $('ledgerExport').disabled = true;
  try {
    const r = await fetch(
      '/api/monthly-ledger/xlsx?' + new URLSearchParams({ site, period: s.period }),
    );
    if (!r.ok) {
      const x = await r.json();
      throw Error(x.error || 'Không xuất được sổ');
    }
    downloadBlob(await r.blob(), 'SO_KIEM_HANG_' + site + '_' + s.period + '.xlsx');
  } catch (e) {
    toast(e.message, true);
  } finally {
    $('ledgerExport').disabled = false;
  }
});

async function confirmLedgerDelete() {
  const site = data.activeSite,
    s = monthlyLedger[site],
    item = s.deleting;
  if (!item || s.deleteBusy) return;
  s.deleteBusy = true;
  $('ledgerConfirmDelete').disabled = true;
  $('ledgerCancelDelete').disabled = true;
  $('ledgerDeleteError').textContent = 'Đang xóa…';
  try {
    const result = await apiJson('/api/monthly-ledger/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        site,
        session_id: item.session_id,
        row_index: item.row_index,
        revision: item.revision,
      }),
    });
    if (result.deleted !== true)
      throw Error(
        'Ứng dụng chưa xác nhận đã xóa. Kiểm tra lại sổ rồi mở lại DEM bằng bản cập nhật mới.',
      );
    s.deleting = null;
    if (site === data.activeSite) {
      await loadMonthlyLedger();
      if (s.result)
        $('ledgerStatus').textContent =
          'Đã xóa khỏi SQLite · ' + s.result.total + ' dòng còn lại trong bộ lọc.';
    }
  } catch (err) {
    if (site === data.activeSite) {
      $('ledgerDeleteConfirm').classList.remove('hidden');
      $('ledgerDeleteError').textContent = 'Không xóa được: ' + err.message;
      $('ledgerStatus').textContent = 'Xóa chưa thành công.';
    }
  } finally {
    s.deleteBusy = false;
    $('ledgerConfirmDelete').disabled = false;
    $('ledgerCancelDelete').disabled = false;
  }
}
$('ledgerConfirmDelete').addEventListener('click', confirmLedgerDelete);
$('ledgerCancelDelete').addEventListener('click', () => {
  const s = monthlyLedger[data.activeSite];
  if (s.deleteBusy) return;
  s.deleting = null;
  $('ledgerDeleteConfirm').classList.add('hidden');
});
