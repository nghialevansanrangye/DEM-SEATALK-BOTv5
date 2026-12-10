'use strict';
(function () {
  const hint = document.getElementById('personalWmsStatus');
  const menu = document.getElementById('personalWmsMenu');
  const account = document.getElementById('personalWmsAccount');
  const login = document.getElementById('personalWmsLogin');
  const connect = document.getElementById('personalWmsConnect');
  const logout = document.createElement('button'); logout.textContent='Đăng xuất / Hủy đăng nhập'; login.after(logout);
  const change = document.createElement('button'); change.textContent='Đổi tài khoản'; logout.after(change);
  const advanced = document.createElement('details');
  const advancedTitle = document.createElement('summary'); advancedTitle.textContent = 'Kết nối thủ công (hỗ trợ)';
  const manual = document.createElement('button'); manual.type = 'button'; manual.textContent = 'Dán cURL / Cookie';
  advanced.append(advancedTitle, manual); change.after(advanced);
  let busy = false, loginRunning = false;

  function updateButtons() {
    login.disabled = busy || loginRunning; logout.disabled = busy; change.disabled = busy || loginRunning;
    manual.disabled = busy || loginRunning;
    if (connect) connect.disabled = busy || loginRunning;
  }

  document.addEventListener('click', (event) => {
    if (!menu.contains(event.target)) menu.open = false;
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && menu.open) {
      menu.open = false;
      menu.querySelector('summary').focus();
    }
  });

  async function refresh(reset = false) {
    try {
      const response = await fetch('/api/wms/session/status', { cache: 'no-store' });
      const result = await response.json();
      if (!response.ok) throw Error('Không đọc được trạng thái kết nối WMS.');
      const connected = Object.entries(result.sites).filter(([, state]) => state.connected);
      hint.textContent = connected.length
        ? connected.map(([site, state]) => site + ' · TK ' + state.account).join(' | ')
        : 'Chưa kết nối WMS. Bấm Đăng nhập WMS.';
      const accounts = [...new Set(connected.map(([, state]) => state.account).filter(Boolean))];
      account.textContent = accounts.length
        ? accounts.map((value) => (/^\d+$/.test(value) ? 'TK ' + value : value)).join(' / ')
        : connected.length
          ? 'Đã kết nối WMS'
          : 'Chưa đăng nhập WMS';
      account.title = hint.textContent;
      const stateResponse = await fetch('/desktop/api/status', {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({args:[]})
      });
      if (stateResponse.ok) {
        const status = await stateResponse.json();
        loginRunning = Boolean(status.connection?.browser_open);
        if (status.login?.detail) hint.textContent = status.login.detail;
        account.title = hint.textContent;
      }
      login.textContent = loginRunning ? 'Đang đăng nhập WMS…' : 'Đăng nhập WMS';
      if (typeof data !== 'undefined') {
        for (const site of SITES) {
          const state = result.sites[site];
          const available = Boolean(state?.connected || state?.can_switch);
          data.connected[site] = available;
          data.skuDetailConfigured[site] = available;
          if (reset) {
            data.skuDetails[site].clear();
            data.sites[site].catalog = [];
            data.sites[site].locationOptions = {};
            makeLookup(data.sites[site]);
          }
        }
        if (typeof updateSite === 'function') updateSite(false);
      }
    } catch (_) {
      hint.textContent = 'Không đọc được kết nối WMS. Kiểm tra cửa sổ DEM và thử lại.';
    } finally {
      updateButtons();
    }
  }

  async function nativeAction(name) {
    if (busy) return;
    busy = true; updateButtons();
    try {
      const response = await fetch('/desktop/api/' + name, {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({args:[]})
      });
      const result = await response.json();
      if (!response.ok || !result.ok) throw Error(result.error || 'Không thực hiện được yêu cầu.');
      await refresh(true);
      hint.textContent = result.message || (name === 'logout_wms' ? 'Đã đăng xuất.' : 'Đã xử lý.');
      return true;
    } catch (error) { hint.textContent = error.message; return false; }
    finally { busy=false; updateButtons(); }
  }
  logout.addEventListener('click', () => void nativeAction('logout_wms'));
  change.addEventListener('click', async () => {
    if (await nativeAction('logout_wms')) await nativeAction('login_wms');
  });
  login.addEventListener('click', () => void nativeAction('login_wms'));
  manual.addEventListener('click', () => window.openWmsManual());
  connect?.addEventListener('click', () => void nativeAction('check_wms'));
  window.addEventListener('dem-wms-session-changed', () => void refresh(true));
  window.addEventListener('focus', () => void refresh());
  updateButtons();
  void refresh();
  setInterval(() => { if (!document.hidden && !busy) void refresh(); }, 3000);
})();
