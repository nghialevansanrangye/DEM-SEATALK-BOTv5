'use strict';

// Save in-progress edits to server SQLite. Do not cache company SKU catalogs in
// browser storage. A draft persists across browser refresh, per warehouse.
function scheduleDraft(site = data.activeSite) {
  if (!data.draftsReady) return;
  clearTimeout(data.draftTimers[site]);
  $('draftStatus').textContent = 'Đang lưu nháp…';
  const seq = ++data.draftSeq[site];
  data.draftTimers[site] = setTimeout(() => persistDraft(site, seq), 700);
}
async function persistDraft(site, seq = data.draftSeq[site]) {
  if (!data.draftsReady || seq !== data.draftSeq[site]) return;
  const s = data.sites[site];
  const body = JSON.stringify({ site, rows: s.scans, cell_list_version_id: s.cellListVersionId });
  if (data.draftSent[site] === body) {
    try {
      await data.draftQueue[site];
      if (site === data.activeSite) $('draftStatus').textContent = 'Đã lưu nháp';
    } catch (_) {
      if (site === data.activeSite) $('draftStatus').textContent = 'Chưa lưu được nháp';
    }
    return;
  }
  data.draftSent[site] = body;
  // Order server writes to prevent an old request overwriting a new edit.
  const prev = data.draftQueue[site];
  data.draftQueue[site] = prev
    .catch(() => {})
    .then(() =>
      apiJson('/api/draft', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...JSON.parse(body),
          draft_revision: data.draftRevision?.[site] ?? null,
        }),
      }).then((result) => {
        data.draftRevision ??= {};
        data.draftRevision[site] = result.draft_revision ?? null;
        return result;
      }),
    );
  try {
    await data.draftQueue[site];
    if (site === data.activeSite && seq === data.draftSeq[site])
      $('draftStatus').textContent = 'Đã lưu nháp';
  } catch (err) {
    if (data.draftSent[site] === body) data.draftSent[site] = '';
    $('draftStatus').textContent = 'Chưa lưu được nháp';
    toast('Không lưu được nháp ' + site + ': ' + err.message, true);
  }
}
async function restoreDrafts() {
  for (const site of SITES) {
    try {
      const saved = await apiJson('/api/draft?site=' + site);
      data.draftRevision ??= {};
      data.draftRevision[site] = saved.draft_revision ?? null;
      const s = data.sites[site];
      s.scans = (saved.rows || [])
        .filter((r) => Array.isArray(r.values) && r.values.length === 43)
        .map((r) => ({
          raw: r.raw || '',
          values: r.values.map((v, i) => (i === 0 ? dayWithoutTime(v) : v)),
          matched: !!r.matched,
          manualLocationId: !!r.manualLocationId,
        }));
      s.cellListVersionId = saved.cell_list_version_id || null;
    } catch (e) {
      toast('Không khôi phục được nháp ' + site + ': ' + e.message, true);
    }
  }
  data.draftsReady = true;
}
async function loadCellListRows(site, versionId) {
  if (!versionId) return null;
  if (data.cellGrids.has(versionId)) return data.cellGrids.get(versionId);
  const record = await apiJson(
    '/api/cell-list/rows?' + new URLSearchParams({ site, version_id: versionId }),
  );
  if (record.site !== site || record.version_id !== versionId || !Array.isArray(record.rows))
    throw new Error('Dữ liệu Cell List không khớp kho.');
  data.cellGrids.set(versionId, record.rows);
  return record.rows;
}
function matrixForRow(site) {
  const s = data.sites[site];
  return data.cellGrids.get(s.cellListVersionId || data.cellStatus[site]?.active?.id) || null;
}
function recalcY(row, site = data.activeSite) {
  if (row.manualLocationId) return;
  row.values[24] = DEM_RULES.locationId(site, row.values, matrixForRow(site));
}
function recalcAllY(site) {
  for (const row of data.sites[site].scans) recalcY(row, site);
}
