'use strict';

const data = {
  skuDetails: { VNDL: new Map(), VNDB: new Map() },
  skuPending: new Map(),
  skuDetailConfigured: { VNDL: false, VNDB: false },
  productImages: { VNDL: new Map(), VNDB: new Map() },
  editorExpanded: false,
  editorTab: 'inventory',
  editorBaseline: null,
  editorRow: null,
  activeSite: 'VNDL',
  view: 'scan',
  headers: [],
  onhandHeaders: [],
  sheetDropdowns: {},
  sheetAutoColumns: {},
  gridPage: 0,
  sites: { VNDL: newSite(), VNDB: newSite() },
  editing: -1,
  qrRow: -1,
  qrPos: 0,
  qrUrl: null,
  maxSearchRows: 50000,
  filterTimer: null,
  draftSent: { VNDL: '', VNDB: '' },
  connected: { VNDL: false, VNDB: false },
  cellStatus: { VNDL: null, VNDB: null },
  cellGrids: new Map(),
  toastTimer: 0,
  draftsReady: false,
  draftTimers: { VNDL: null, VNDB: null },
  draftSeq: { VNDL: 0, VNDB: 0 },
  draftQueue: { VNDL: Promise.resolve(), VNDB: Promise.resolve() },
};
function newSite() {
  return {
    reviewPage: 0,
    undo: [],
    redo: [],
    catalog: [],
    locationOptions: {},
    lookup: new Map(),
    lookupNoZero: new Map(),
    sourceInfo: 'Chưa nhập dữ liệu',
    onhandInfo: 'Chưa nhập dữ liệu',
    onhandMap: new Map(),
    scans: [],
    cellListVersionId: null,
  };
}
const $ = (id) => document.getElementById(id);
const escapeHtml = (s) =>
  String(s ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const clean = (s) =>
  String(s ?? '')
    .trim()
    .toLowerCase()
    .replace(/\s+/g, ' ');
const compactNumber = (n) => Number(n).toLocaleString('vi-VN');
const siteData = () => data.sites[data.activeSite];
const dateVN = () =>
  new Intl.DateTimeFormat('vi-VN', {
    timeZone: 'Asia/Ho_Chi_Minh',
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(new Date());
const dayVN = () =>
  new Intl.DateTimeFormat('vi-VN', {
    timeZone: 'Asia/Ho_Chi_Minh',
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
  }).format(new Date());
function dayWithoutTime(value) {
  const text = String(value ?? '');
  return /\d{1,2}:\d{2}/.test(text) ? text.match(/\b\d{1,2}\/\d{1,2}\/\d{4}\b/)?.[0] || text : text;
}
const colLetter = (i) => {
  let s = '',
    n = i + 1;
  while (n) {
    n--;
    s = String.fromCharCode(65 + (n % 26)) + s;
    n = Math.floor(n / 26);
  }
  return s;
};

function toast(message, error = false) {
  const t = $('toast');
  t.textContent = message;
  t.classList.toggle('error', error);
  t.classList.remove('hidden');
  clearTimeout(data.toastTimer);
  data.toastTimer = setTimeout(() => t.classList.add('hidden'), 4800);
}
async function apiJson(url, opts = {}) {
  let resp;
  try {
    resp = await fetch(url, opts);
  } catch (e) {
    setConnection(false);
    throw new Error(
      'Không kết nối được dịch vụ nội bộ của DEM. Đóng và mở lại ứng dụng bằng MO_DEM.bat.',
    );
  }
  setConnection(true);
  const typ = resp.headers.get('content-type') || '';
  const content = typ.includes('json') ? await resp.json() : await resp.text();
  if (!resp.ok) throw new Error((content && content.error) || `HTTP ${resp.status}`);
  if (!typ.includes('json'))
    throw new Error('Dịch vụ nội bộ trả dữ liệu không hợp lệ. Hãy đóng và mở lại ứng dụng DEM.');
  return content;
}
async function requestXlsx(rows, site) {
  const resp = await fetch('/api/export', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ headers: data.headers, rows }),
  });
  if (!resp.ok) {
    const x = await resp.json();
    throw new Error(x.error || 'Không xuất được Excel');
  }
  downloadBlob(await resp.blob(), `DEM_${site}_${Date.now()}.xlsx`);
}
function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob),
    a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}
function rowsValues() {
  return siteData().scans.map((s) => s.values);
}
function csvCell(v) {
  const text = String(v ?? '');
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}
function csvText(rows) {
  return '\uFEFF' + [data.headers, ...rows].map((r) => r.map(csvCell).join(',')).join('\r\n');
}
function warnIfUnsaved(e) {
  if (editorDirty() || SITES.some((s) => data.sites[s].scans.length)) {
    e.preventDefault();
    e.returnValue = '';
  }
}

function updateSite(saveDraft = true) {
  $('siteVNDL').classList.toggle('selected', data.activeSite === 'VNDL');
  $('siteVNDB').classList.toggle('selected', data.activeSite === 'VNDB');
  $('siteLabel').textContent = data.activeSite + ' — ' + LABELS[data.activeSite];
  const s = siteData();
  if (data.editorRow && !s.scans.includes(data.editorRow)) closeEditor(true);
  $('statCatalog').textContent = compactNumber(s.catalog.length);
  $('statDuplicates').textContent = compactNumber(duplicateCount(s));
  $('catalogInfo').textContent = s.sourceInfo;
  $('onhandInfo').textContent = s.onhandInfo;
  $('apiInfo').textContent = data.connected[data.activeSite]
    ? 'WMS đã cấu hình · lấy dữ liệu theo mã khi quét.'
    : 'Chưa cấu hình API: hãy nhập Excel/CSV trước.';
  if (data.view === 'scan') renderScans();
  renderSourcePreview();
  if (saveDraft) scheduleDraft();
  if ($('historyDialog').open) {
    void loadHistory();
    if (typeof loadMonthlyLedger === 'function') void loadMonthlyLedger();
  }
}
function duplicateCount(s) {
  let count = 0;
  for (const quantity of duplicateMap(s).values()) {
    if (quantity > 1) count += quantity;
  }
  return count;
}
function duplicateMap(s) {
  const counts = new Map();
  for (const r of s.scans) {
    const sku = clean(r.values[7]);
    if (sku) counts.set(sku, (counts.get(sku) || 0) + 1);
  }
  return counts;
}
function setSite(site) {
  if (!SITES.includes(site) || site === data.activeSite) return;
  if (editorDirty() && !confirm('Bạn có thay đổi chưa lưu. Bỏ thay đổi để chuyển kho?')) return;
  closeEditor(true);
  activeCell = null;
  findCursor = -1;
  $('formulaInput').value = '';
  data.gridPage = 0;
  data.activeSite = site;
  updateSite();
  loadCellListStatus(site);
  $('scanInput').focus();
}
const TITLES = {
  scan: 'Bảng kiểm kê',
};
function switchView(view) {
  if (!TITLES[view]) return;
  data.view = view;
  for (const name of Object.keys(TITLES)) {
    $('view-' + name).classList.toggle('hidden', name !== view);
    document
      .querySelector(`.nav-link[data-view="${name}"]`)
      ?.classList.toggle('active', name === view);
  }
  $('pageTitle').textContent = TITLES[view];
  if (view === 'scan') {
    renderScans();
    $('scanInput').focus();
  }
}
function openSources() {
  $('sourceDialog').showModal();
  renderSourcePreview();
  void loadCellListStatus();
  $('closeSourcesDialog').focus();
}

function renderSourcePreview() {
  if ($('sourceDialog').open === false) return;
  const s = siteData(),
    term = clean($('sourceSearch').value),
    filtered = s.catalog.filter(
      (r) =>
        !term ||
        [r.sku, r.name, r.location, r.row[29], r.row[30]].some((v) => clean(v).includes(term)),
    );
  $('sourcePreviewCount').textContent =
    `${filtered.length} / ${s.catalog.length} SKU · Hiển thị tối đa 200 dòng`;
  $('sourcePreviewBody').innerHTML =
    filtered
      .slice(0, 200)
      .map(
        (r) =>
          `<tr><td>${escapeHtml(r.sku)}</td><td>${escapeHtml(r.name)}</td><td>${escapeHtml(r.qty)}</td><td>${escapeHtml(r.location)}</td><td>${escapeHtml(r.row[30] || r.row[29] || '')}</td></tr>`,
      )
      .join('') ||
    '<tr><td colspan="5">Chưa có dữ liệu khớp. Đồng bộ WMS hoặc nhập file nguồn.</td></tr>';
}
async function init() {
  bindEvents();
  $('cellPeriod').value = new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'Asia/Ho_Chi_Minh',
    year: 'numeric',
    month: '2-digit',
  }).format(new Date());
  try {
    const [schema, status] = await Promise.all([apiJson('/schema.json'), apiJson('/api/status')]);
    data.headers = schema.headers;
    data.onhandHeaders = schema.onhand_headers;
    data.sheetDropdowns = schema.sheet_dropdowns || {};
    data.sheetAutoColumns = schema.sheet_auto_columns || {};
    data.connected = status.configured;
    $('currentUser').textContent = 'DEM Desktop';
    data.maxSearchRows = status.max_search_rows || 50000;
    data.skuDetailConfigured = status.sku_detail_configured || { VNDL: false, VNDB: false };
    await restoreDrafts();
    await Promise.all(SITES.map(loadProductImages));
    updateSite();
    await Promise.all([loadCellListStatus('VNDL'), loadCellListStatus('VNDB')]);
    updateSite();
  } catch (e) {
    toast('Không thể tải cấu hình ứng dụng: ' + e.message, true);
  }
  $('scanInput').focus();
}
