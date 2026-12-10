'use strict';

// Query a single SKU/UPC. No background zone synchronization.
async function lookupWmsSku(site, code) {
  if (!data.connected[site] || !/^[0-9]+(?:_[0-9]+)?$/.test(code)) return null;
  const resp = await apiJson('/api/catalog?' + new URLSearchParams({ site, sku: code }));
  if (!Array.isArray(resp.rows)) throw new Error('WMS không trả danh sách SKU hợp lệ.');
  const s = data.sites[site];
  const items = resp.rows.length ? catalogFromRows(resp.rows) : [];
  for (const item of items) {
    s.catalog = s.catalog.filter((old) => old.sku !== item.sku);
    s.catalog.push(item);
  }
  Object.assign(s.locationOptions, resp.location_options || {});
  makeLookup(s);
  // Return only this response, never a stale catalog match as warehouse proof.
  return items.find((item) => item.sku === code) || (items.length === 1 ? items[0] : null);
}

async function verifyScanWarehouse(site, code) {
  if (!/^[0-9]+(?:_[0-9]+)?$/.test(code))
    throw new Error('Mã SKU/UPC không hợp lệ. Chưa thêm dòng.');
  if (!data.connected[site])
    throw new Error('Chưa cấu hình WMS ' + site + '. Không thể kiểm tra kho; chưa thêm dòng.');
  const current = await lookupWmsSku(site, code);
  if (current) return current;
  const other = SITES.find((warehouse) => warehouse !== site);
  if (!data.connected[other])
    throw new Error(
      'Không thấy SKU tại ' +
        site +
        '; WMS ' +
        other +
        ' chưa cấu hình để đối chiếu. Chưa thêm dòng.',
    );
  // Inspect the other warehouse without modifying its catalog, draft or selected site.
  const result = await apiJson('/api/catalog?' + new URLSearchParams({ site: other, sku: code }));
  if (!Array.isArray(result.rows))
    throw new Error('Không kiểm tra được kho ' + other + '. Chưa thêm dòng.');
  if (result.rows.length)
    throw new Error(
      'SKU này có tồn ở ' +
        other +
        ', không có tại ' +
        site +
        '. Hãy chọn kho ' +
        other +
        ' rồi quét lại.',
    );
  throw new Error(
    'Không tìm thấy SKU trong tồn WMS của cả hai kho. Chưa thêm dòng để tránh nhập nhầm.',
  );
}
