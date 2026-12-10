// Local durability transport only. Order/SKU matching stays in the QC view.
// Serial saves plus a server revision prevent stale tabs overwriting inspections.
(() => {
  class QcScanState {
    constructor({acceptDraft, onError}) {
      this.acceptDraft = acceptDraft;
      this.onError = onError;
      this.draftId = null;
      this.revision = 0;
      this.pending = null;
      this.unconfirmed = null;
      this.inflight = null;
    }

    attach(draft) {
      if (this.draftId === draft.id) return;
      this.draftId = draft.id;
      this.revision = draft.scan_state?.revision || 0;
      this.pending = null;
      this.unconfirmed = null;
    }

    save(draft, state) {
      this.attach(draft);
      this.pending = {draft_id: draft.id, site: draft.site, ...state};
      // The view remains responsive; Run and commands await flush explicitly.
      this.flush().catch(error => this.onError(error));
    }

    async flush() {
      // A scan may arrive while a previous drain is resolving. Recheck pending
      // after awaiting it so Run can never overtake that last confirmation.
      do {
        if (!this.inflight) {
          this.inflight = this.drain().finally(() => { this.inflight = null; });
        }
        await this.inflight;
      } while (this.pending || this.unconfirmed);
    }

    async drain() {
      while (this.pending || this.unconfirmed) {
        // The server may have committed even if its response was lost. Keep
        // that snapshot until acknowledged, then send any newer scanner input.
        const snapshot = this.unconfirmed || this.pending;
        this.unconfirmed = snapshot;
        const response = await fetch('/desktop/api/save_qc_scan_state', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({args: [{...snapshot, scan_revision: this.revision}]})
        });
        // A newer draft may have been loaded while the old request completed.
        if (snapshot.draft_id !== this.draftId) continue;
        if (!response.ok) throw new Error('Chưa lưu được kiểm hàng: HTTP ' + response.status);
        const result = await response.json();
        // Parsing the response body is asynchronous too. Never let an old
        // response replace the new draft or clear its pending confirmation.
        if (snapshot.draft_id !== this.draftId) continue;
        if (result.ok === false) {
          this.unconfirmed = null;
          const detail = result.message || result.error || 'Chưa lưu được kiểm hàng.';
          const recovery = result.code === 'qc_state_conflict'
            ? ' Tải lại trang ứng dụng để lấy trạng thái đã lưu; phần đang hiển thị chưa được ghi.' : '';
          throw new Error(detail + recovery);
        }
        const draft = result.data?.qc_draft;
        if (!draft || draft.id !== snapshot.draft_id || !draft.scan_state) {
          throw new Error('Máy chủ chưa xác nhận lưu kiểm hàng.');
        }
        this.revision = draft.scan_state.revision;
        this.acceptDraft(draft);
        this.unconfirmed = null;
        if (this.pending === snapshot) this.pending = null;
      }
    }
  }

  window.QcScanState = QcScanState;
})();
