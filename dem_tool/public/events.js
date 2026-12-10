'use strict';

function bindEvents() {
  bindSkuImagePreview();
  $('closeWorkspace').addEventListener('click', async () => {
    const button = $('closeWorkspace');
    button.disabled = true;
    try {
      const result = await apiJson('/desktop/api/close_workbench', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ args: [] }),
      });
      if (!result.ok) throw new Error(result.error || 'Không thể đóng DEM Workspace.');
      button.disabled = false;
    } catch (error) {
      button.disabled = false;
      toast('Không thể đóng DEM Workspace: ' + error.message, true);
    }
  });
  $('siteVNDL').addEventListener('click', () => setSite('VNDL'));
  $('siteVNDB').addEventListener('click', () => setSite('VNDB'));
  document
    .querySelectorAll('.nav-link')
    .forEach((n) => n.addEventListener('click', () => switchView(n.dataset.view)));
  $('scanInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      makeScan($('scanInput').value);
    }
  });
  $('scanButton').addEventListener('click', () => makeScan($('scanInput').value));
  $('catalogFile').addEventListener('change', (e) => loadFile(e.target.files[0], 'catalog'));
  $('onhandFile').addEventListener('change', (e) => loadFile(e.target.files[0], 'onhand'));
  $('closeSourcesDialog').addEventListener('click', () => $('sourceDialog').close());
  $('sourceDialog').addEventListener('click', (e) => {
    if (e.target === $('sourceDialog')) $('sourceDialog').close();
  });
  $('cellUploadButton').addEventListener('click', uploadCellList);
  $('cellRefreshButton').addEventListener('click', () => loadCellListStatus());
  $('cellListVersions').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-activate]');
    if (btn) activateCellList(btn.dataset.activate);
  });
  $('csvButton').addEventListener('click', exportCsv);
  $('xlsxButton').addEventListener('click', exportXlsx);
  $('copyButton').addEventListener('click', copyTsv);
  $('saveButton').addEventListener('click', saveHistory);
  $('clearButton').addEventListener('click', clearScans);
  $('refreshHistory').addEventListener('click', loadHistory);
  $('openHistoryButton').addEventListener('click', () => {
    $('historyDialog').showModal();
    void loadHistory();
    void loadMonthlyLedger();
  });
  $('closeHistoryDialog').addEventListener('click', () => $('historyDialog').close());
  $('advancedSheet').addEventListener('toggle', () => {
    if ($('advancedSheet').open) renderSheetGrid();
  });
  $('reviewPrev').addEventListener('click', () => {
    siteData().reviewPage--;
    renderReviewTable();
  });
  $('reviewNext').addEventListener('click', () => {
    siteData().reviewPage++;
    renderReviewTable();
  });
  $('gridPrev').addEventListener('click', () => {
    data.gridPage--;
    renderSheetGrid();
  });
  $('gridNext').addEventListener('click', () => {
    data.gridPage++;
    renderSheetGrid();
  });
  $('sheetGridBody').addEventListener('change', gridChange);
  $('sheetGridBody').addEventListener('paste', gridPaste);
  $('sheetGridBody').addEventListener('keydown', gridKeydown);
  $('editorFields').addEventListener('change', editorPreviewChange);
  $('sheetGridBody').addEventListener('click', (e) => {
    const target = e.target.closest('button');
    if (!target) return;
    if (target.dataset.edit !== undefined) openEditor(Number(target.dataset.edit));
    if (target.dataset.delete !== undefined) deleteScan(Number(target.dataset.delete));
    if (target.dataset.qr !== undefined) openQR(Number(target.dataset.qr));
  });
  $('expandEditor').addEventListener('click', () => {
    data.editorExpanded = !data.editorExpanded;
    applyEditorSize();
  });
  $('closeEditor').addEventListener('click', () => closeEditor());
  $('cancelEditor').addEventListener('click', () => closeEditor());
  $('applyEditor').addEventListener('click', saveEditor);
  document
    .querySelectorAll('[data-editor-tab]')
    .forEach((el) => el.addEventListener('click', () => switchEditorTab(el.dataset.editorTab)));
  $('reviewTableBody').addEventListener('click', (e) => {
    const remove = e.target.closest('[data-review-delete]');
    if (remove) {
      deleteScan(Number(remove.dataset.reviewDelete));
      return;
    }
    const row = e.target.closest('[data-review-row]');
    if (row) openEditor(Number(row.dataset.reviewRow));
  });
  $('reviewTableBody').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      const row = e.target.closest('[data-review-row]');
      if (row) openEditor(Number(row.dataset.reviewRow));
    }
  });
  $('refreshSkuImages').addEventListener('click', () => {
    const row = data.editorRow;
    if (row) void loadSkuDetail(data.activeSite, row.values[7], row, true);
  });
  document.addEventListener(
    'error',
    (e) => {
      if (e.target.matches?.('img.product-photo')) {
        e.target.classList.add('hidden');
        e.target.parentElement.classList.add('image-missing');
      }
    },
    true,
  );
  $('closeQR').addEventListener('click', closeQR);
  $('qrPrev').addEventListener('click', () => moveQR(-1));
  $('qrNext').addEventListener('click', () => moveQR(1));
  $('historyList').addEventListener('click', (e) => {
    const button = e.target.closest('button[data-history]');
    if (button) {
      window.location.href = '/api/history/' + button.dataset.history + '/xlsx';
    }
  });
  $('columnPreset').addEventListener('change', renderSheetGrid);
  $('sourceSearch').addEventListener('input', () => {
    clearTimeout(data.filterTimer);
    data.filterTimer = setTimeout(renderSourcePreview, 180);
  });
  $('findNext').addEventListener('click', findNextRow);
  $('findSku').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') findNextRow();
  });
  document
    .querySelectorAll('[data-open-source]')
    .forEach((el) => el.addEventListener('click', openSources));
  $('sheetGridBody').addEventListener('focusin', selectCell);
  $('formulaInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      commitFormula();
    }
  });
  $('formulaInput').addEventListener('change', commitFormula);
  $('sheetGridHead').addEventListener('pointerdown', startResize);
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.more-actions') || e.target.closest('.more-actions button'))
      document.querySelectorAll('.more-actions[open]').forEach((x) => (x.open = false));
  });
  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      e.preventDefault();
      if (editorDirty()) saveEditor();
      const el = document.activeElement;
      if (el?.matches?.('[data-row][data-field]'))
        el.dispatchEvent(new Event('change', { bubbles: true }));
      if (el === $('formulaInput')) commitFormula();
      clearTimeout(data.draftTimers[data.activeSite]);
      persistDraft(data.activeSite);
    }
  });
  window.addEventListener('beforeunload', warnIfUnsaved);
}
