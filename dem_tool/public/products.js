'use strict';

function deriveGap(row) {
  const a = String(row.values[9]).trim(),
    b = String(row.values[10]).trim();
  row.values[11] =
    a !== '' && b !== '' && Number.isFinite(Number(a)) && Number.isFinite(Number(b))
      ? String(Number(b) - Number(a))
      : '';
}
function closeDrawerBeforeDelete() {
  if (editorDirty() && !confirm('Bỏ thay đổi chưa lưu và xóa dòng này?')) return false;
  closeEditor(true);
  return true;
}
function rowStatus(row) {
  if (!row.values[7]) return { label: 'Thiếu SKU', style: 'pending' };
  if (row.values[10] === '' || !Number.isFinite(Number(row.values[10])))
    return { label: 'Cần nhập SL', style: 'pending' };
  if (!row.matched) return { label: 'Chưa khớp mã', style: 'pending' };
  return { label: 'Đã nhập', style: 'done' };
}
function safeSkuImage(value) {
  if (typeof value !== 'string') return '';
  try {
    const u = new URL(value);
    return u.protocol === 'https:' &&
      u.hostname === 'mms.img.susercontent.com' &&
      !u.username &&
      !u.password &&
      !u.search &&
      !u.hash
      ? value
      : '';
  } catch (_) {
    return '';
  }
}
function renderSkuGallery(sku) {
  const details = data.skuDetails[data.activeSite].get(sku),
    images = (details?.images || []).map(safeSkuImage).filter(Boolean);
  $('skuImageCount').textContent = images.length ? `${images.length} ảnh từ WMS` : 'Ảnh từ WMS';
  $('skuImageGallery').innerHTML =
    images
      .map(
        (src, i) =>
          `<button type="button" class="sku-image-open" data-sku-image="${escapeHtml(src)}" data-image-position="${i + 1}" aria-label="Xem ảnh SKU ${i + 1}"><img src="${escapeHtml(src)}" loading="lazy" alt="Ảnh SKU ${i + 1}"></button>`,
      )
      .join('') || '<small>Chưa có ảnh API cho SKU này.</small>';
  const raw = details?.abc_code,
    label = details?.abc_label;
  $('wmsAbcHint').textContent =
    raw !== null && raw !== undefined
      ? `ABC WMS: ${label || 'mã ' + raw + ' (chưa có bảng quy đổi)'} · Cột ABC dùng mã chữ từ file tham chiếu hoặc bảng mã WMS đã xác nhận.`
      : '';
}
function previewSkuImage(event) {
  const button = event.target.closest('[data-sku-image]');
  if (!button || !$('skuImageGallery').contains(button)) return;
  const source = safeSkuImage(button.dataset.skuImage);
  if (!source) return;
  const dialog = $('skuImageDialog');
  const image = $('skuImagePreview');
  image.src = source;
  image.alt = 'Ảnh SKU ' + button.dataset.imagePosition;
  $('skuImagePreviewTitle').textContent = image.alt;
  if (!dialog.open) dialog.showModal();
}
function bindSkuImagePreview() {
  $('skuImageGallery').addEventListener('click', previewSkuImage);
  $('closeSkuImagePreview').addEventListener('click', () => $('skuImageDialog').close());
  $('skuImageDialog').addEventListener('close', () => $('skuImagePreview').removeAttribute('src'));
}
function applyWmsDetails(site, sku, row, details) {
  if (!row || !data.sites[site].scans.includes(row) || row.values[7] !== sku) return;
  const fills = [
    [8, details.name],
    [27, details.supplier_id],
    [28, details.supplier_name],
    [30, details.category],
    [29, details.shop_id],
    [17, details.abc_label],
  ];
  for (const [i, value] of fills)
    if (!String(row.values[i] ?? '').trim() && value) {
      row.values[i] = String(value);
      if (site === data.activeSite && data.editorRow === row && data.editorBaseline) {
        const field = $('editorFields').querySelector(`[data-field="${i}"]`);
        if (field && field.value === String(data.editorBaseline[i] ?? '')) {
          field.value = row.values[i];
          data.editorBaseline[i] = row.values[i];
        }
      }
    }
  scheduleDraft(site);
}
async function loadSkuDetail(site, sku, row, refresh = false) {
  if (!sku || !data.skuDetailConfigured[site]) return;
  const key = site + ':' + sku;
  try {
    let details = data.skuDetails[site].get(sku);
    if (!details || refresh) {
      if (!data.skuPending.has(key))
        data.skuPending.set(
          key,
          apiJson(
            '/api/wms/sku-detail?' +
              new URLSearchParams({ site, sku, ...(refresh ? { refresh: '1' } : {}) }),
          )
            .then((result) => {
              if (result.site !== site || result.sku !== sku)
                throw new Error('Chi tiết WMS không khớp kho/SKU.');
              result.images = (result.images || []).map(safeSkuImage).filter(Boolean);
              data.skuDetails[site].set(sku, result);
              return result;
            })
            .finally(() => data.skuPending.delete(key)),
        );
      details = await data.skuPending.get(key);
    }
    applyWmsDetails(site, sku, row, details);
    if (site === data.activeSite) {
      refreshVisibleProductImages(site, sku);
      if (data.editorRow === row) {
        renderDrawerProduct(row);
        $('imageUploadStatus').textContent = details.images.length
          ? `Đã nhận ${details.images.length} ảnh thật từ WMS.`
          : 'WMS chưa có ảnh cho SKU này.';
      }
    }
  } catch (e) {
    if (site === data.activeSite && data.editorRow === row)
      $('imageUploadStatus').textContent = 'Chưa lấy được ảnh WMS: ' + e.message;
  }
}
function productImageHtml(sku, site = data.activeSite) {
  const revision = data.productImages[site].get(sku);
  const remote = data.skuDetails[site].get(sku)?.images?.[0];
  const src = revision
    ? '/api/product-image?' + new URLSearchParams({ site, sku, revision })
    : safeSkuImage(remote);
  return `<span class="product-thumb ${src ? '' : 'image-missing'}">${src ? `<img class="product-photo" src="${escapeHtml(src)}" loading="lazy" alt="Ảnh sản phẩm">` : ''}<span class="photo-placeholder" aria-hidden="true">▧</span></span>`;
}
function refreshVisibleProductImages(site, sku) {
  if (site !== data.activeSite) return;
  for (const tr of $('reviewTableBody').querySelectorAll('[data-review-row]')) {
    const row = data.sites[site].scans[Number(tr.dataset.reviewRow)];
    if (row?.values[7] === sku) {
      const thumb = tr.querySelector('.product-thumb');
      if (thumb) thumb.outerHTML = productImageHtml(sku, site);
    }
  }
}
function renderReviewTable() {
  const rows = siteData().scans;
  $('reviewTotal').textContent = rows.length;
  $('reviewPending').textContent = rows.filter((row) => rowStatus(row).style === 'pending').length;
  $('reviewEmpty').classList.toggle('hidden', rows.length > 0);
  const pages = Math.max(1, Math.ceil(rows.length / 100));
  siteData().reviewPage = Math.max(0, Math.min(siteData().reviewPage, pages - 1));
  const start = siteData().reviewPage * 100;
  $('reviewPageInfo').textContent = rows.length
    ? `${start + 1}–${Math.min(start + 100, rows.length)} / ${rows.length} sản phẩm`
    : '0 sản phẩm';
  $('reviewPrev').disabled = siteData().reviewPage === 0;
  $('reviewNext').disabled = siteData().reviewPage >= pages - 1;
  $('reviewTableBody').innerHTML = rows
    .slice(start, start + 100)
    .map((row, offset) => {
      const i = start + offset;
      const v = row.values,
        status = rowStatus(row),
        selected = data.editorRow === row;
      return `<tr data-review-row="${i}" tabindex="0" class="${selected ? 'selected' : ''}" aria-label="Sửa ${escapeHtml(v[8] || v[7] || 'dòng mới')}"><td>${escapeHtml(dayWithoutTime(v[0]))}</td><td><div class="product-cell">${productImageHtml(v[7])}<span><strong>${escapeHtml(v[8] || 'Sản phẩm chưa có tên')}</strong><small>${escapeHtml(v[7] || 'Chưa nhập SKU')}</small></span></div></td><td class="qty">${escapeHtml(v[9] || '—')}</td><td class="qty">${escapeHtml(v[10] || '—')}</td><td><span class="review-badge ${status.style}">${status.label}</span></td><td class="location-cell" title="${escapeHtml(v[23])}">${escapeHtml(v[23] || '—')}</td><td><button class="icon-button" data-review-delete="${i}" title="Xóa dòng" aria-label="Xóa dòng ${i + 1}">×</button><span class="row-chevron">›</span></td></tr>`;
    })
    .join('');
}
function renderDrawerProduct(row) {
  renderSkuGallery(row.values[7]);
  $('drawerProduct').innerHTML =
    productImageHtml(row.values[7]) +
    `<div><strong>${escapeHtml(row.values[8] || 'Sản phẩm mới')}</strong><small>SKU: ${escapeHtml(row.values[7] || 'Chưa nhập mã')}</small></div><span class="drawer-site">${data.activeSite}</span>`;
}
async function loadProductImages(site) {
  try {
    const result = await apiJson('/api/product-images?site=' + site);
    if (result.site !== site) throw new Error('Ảnh sai kho.');
    data.productImages[site] = new Map(result.items.map((x) => [x.sku, x.revision]));
  } catch (e) {
    toast('Chưa tải được danh sách ảnh ' + site + ': ' + e.message, true);
  }
}
