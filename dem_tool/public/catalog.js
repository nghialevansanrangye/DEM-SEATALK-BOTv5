'use strict';

const ONHAND_COLUMNS = [
  [6, 6],
  [17, 5],
  [27, 2],
  [28, 3],
  [29, 4],
  [30, 1],
];
function applySourceMetadata(values, item, onhand) {
  if (item) {
    values[8] = item.name;
    values[9] = item.qty;
    values[23] = item.location;
  }
  if (!onhand.length) return;
  for (const [target, source] of ONHAND_COLUMNS) values[target] = onhand[source] || '';
}

function tokenize(v) {
  return String(v ?? '')
    .toLowerCase()
    .split(/[^a-z0-9-]+/)
    .filter(Boolean);
}
function stripZero(s) {
  return s.replace(/^0+(?=.)/, '');
}
function normCode(s) {
  return String(s ?? '')
    .trim()
    .toLowerCase()
    .replace(/^[^a-z0-9-]+|[^a-z0-9-]+$/g, '');
}
function makeLookup(s) {
  const m = new Map(),
    z = new Map();
  for (const item of s.catalog) {
    const sku = String(item.sku ?? '').trim();
    if (!sku) continue;
    // The full SKU is matched first, even if it contains underscores.
    const full = sku.toLowerCase();
    if (!m.has(full)) m.set(full, item);
    for (const cell of item.row) {
      for (const token of tokenize(cell)) {
        if (!m.has(token)) m.set(token, item);
        const noZero = stripZero(token);
        if (!z.has(noZero)) z.set(noZero, item);
      }
    }
  }
  s.lookup = m;
  s.lookupNoZero = z;
}
function findItem(s, code) {
  const full = clean(code),
    norm = normCode(code);
  return s.lookup.get(full) || s.lookup.get(norm) || s.lookupNoZero.get(stripZero(norm)) || null;
}
function hasHeader(row) {
  const sample = row.map(clean).slice(0, 45);
  return sample.some((s) =>
    /^(sku|sku id|sku_id|product sku|product code|product name|sku name|barcode|upc|ean|quantity|qty|location|supplier id|mã sku|tên hàng|mã hàng|mã vạch)$/i.test(
      s,
    ),
  );
}
function columnIndex(headers, candidates, defaultVal = -1) {
  for (const match of candidates) {
    const idx = headers.findIndex((h) => clean(h) === clean(match));
    if (idx >= 0) return idx;
  }
  for (const match of candidates) {
    const idx = headers.findIndex((h) => clean(h).includes(clean(match)));
    if (idx >= 0) return idx;
  }
  return defaultVal;
}
function catalogFromRows(rows) {
  if (!rows.length) throw new Error('File SKU rỗng.');
  const header = hasHeader(rows[0]);
  const heads = header ? rows[0] : [];
  const cfg = header
    ? {
        sku: columnIndex(heads, [
          'sku id',
          'sku',
          'sku_code',
          'product sku',
          'seller sku',
          'mã sku',
          'mã hàng',
        ]),
        name: columnIndex(heads, ['product name', 'sku name', 'name', 'tên sản phẩm', 'tên hàng']),
        qty: columnIndex(heads, ['wms qty', 'quantity', 'qty', 'onhand qty', 'số lượng']),
        location: columnIndex(heads, [
          'location id',
          'location',
          'map location',
          'bin location',
          'vị trí',
        ]),
      }
    : { sku: 0, name: 1, qty: 5, location: 12 };
  if (cfg.sku < 0)
    throw new Error('Không tìm thấy cột SKU. Hãy gửi tên cột để chỉnh mapping API/CSV.');
  const result = [];
  for (const row of rows.slice(header ? 1 : 0)) {
    const sku = String(row[cfg.sku] ?? '').trim();
    if (!sku) continue;
    result.push({
      sku,
      name: String(row[cfg.name] ?? ''),
      qty: String(row[cfg.qty] ?? ''),
      location: String(row[cfg.location] ?? ''),
      row,
    });
  }
  return result;
}
function onhandFromRows(rows) {
  if (!rows.length) throw new Error('File Onhand rỗng.');
  const header = hasHeader(rows[0]);
  const heads = header ? rows[0] : data.onhandHeaders;
  const mapCols = data.onhandHeaders.map((wanted, i) =>
    header ? columnIndex(heads, [wanted], i) : i,
  );
  const transformed = rows
    .slice(header ? 1 : 0)
    .map((row) => mapCols.map((idx) => String(row[idx] ?? '')));
  const map = new Map();
  for (const row of transformed) {
    const sku = clean(row[0]);
    if (sku && !map.has(sku)) map.set(sku, row);
  }
  return { rows: transformed, map };
}
function updateCatalog(rows, source) {
  const s = siteData();
  const catalog = catalogFromRows(rows);
  s.catalog = catalog;
  s.locationOptions = {};
  makeLookup(s);
  s.sourceInfo = `${compactNumber(catalog.length)} SKU từ ${source}`;
  updateSite(false);
  toast(`Đã nạp ${compactNumber(catalog.length)} SKU cho ${data.activeSite}.`);
}
function updateOnhand(rows, source) {
  const s = siteData();
  const parsed = onhandFromRows(rows);
  s.onhandMap = parsed.map;
  s.onhandInfo = `${compactNumber(parsed.map.size)} SKU từ ${source}`;

  updateSite(false);
  toast(`Đã nhập ${compactNumber(parsed.map.size)} SKU Onhand cho ${data.activeSite}`);
}
async function loadFile(file, type) {
  if (!file) return;
  const selected = data.activeSite;
  const input = type === 'catalog' ? 'catalogFile' : 'onhandFile';
  try {
    $(input).disabled = true;
    toast('Đang đọc dữ liệu ' + file.name + '...');
    const sheet = type === 'onhand' ? 'Onhand' : 'input BF';
    const response = await apiJson(
      '/api/parse?filename=' +
        encodeURIComponent(file.name) +
        '&sheet=' +
        encodeURIComponent(sheet),
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: await file.arrayBuffer(),
      },
    );
    if (data.activeSite !== selected)
      throw new Error('Bạn đã chuyển kho trong lúc nạp. Hãy nạp lại để tránh sai kho.');
    if (type === 'catalog')
      updateCatalog(response.rows, file.name + (response.sheet ? ' · ' + response.sheet : ''));
    else updateOnhand(response.rows, file.name + (response.sheet ? ' · ' + response.sheet : ''));
  } catch (err) {
    toast(err.message, true);
  } finally {
    $(input).disabled = false;
    $(input).value = '';
  }
}
