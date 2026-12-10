(() => {
  const dialog = document.getElementById('demSettings');
  if (!dialog) return;
  const section = dialog.querySelector('[data-section="overview"]');
  const card = document.createElement('article');
  card.className = 'settings-card';
  card.innerHTML = `<h4>Tự đăng nhập lại WMS</h4>
    <p class="settings-muted">Lưu sau khi đã đăng nhập WMS một lần. Khi hết phiên, DEM tự đăng nhập để tiếp tục check từ SeaTalk. Máy chạy DEM cần được bật.</p>
    <form id="wmsAutoLoginForm" autocomplete="off">
      <label class="settings-field">Tài khoản WMS (User ID)<input id="wmsAutoUser" autocomplete="off" maxlength="254" required></label>
      <label class="settings-field">Mật khẩu<input id="wmsAutoPassword" type="password" autocomplete="new-password" maxlength="512" required></label>
      <p class="settings-muted">Thông tin được lưu trong Credential Manager của Windows trên máy này.</p>
      <div class="settings-actions"><button type="submit" class="btn primary">Lưu tự đăng nhập</button>
      <button id="wmsAutoRemove" type="button" class="btn outline">Xóa thông tin đã lưu</button></div>
    </form><p id="wmsAutoStatus" role="status"></p>`;
  section.querySelector('.settings-card').after(card);
  const user = card.querySelector('#wmsAutoUser');
  const password = card.querySelector('#wmsAutoPassword');
  const status = card.querySelector('#wmsAutoStatus');
  async function call(method, args = []) {
    const response = await fetch('/desktop/api/' + method, {method:'POST',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({args})});
    const result = await response.json();
    if (!response.ok || result.ok === false) throw Error(result.error || 'Chưa lưu được thông tin.');
    return result;
  }
  async function refresh() {
    try {
      const result = await call('autologin_status');
      user.value = result.username || '';
      status.textContent = result.configured ? 'Đã bật tự đăng nhập lại WMS.' : 'Chưa lưu thông tin tự đăng nhập.';
    } catch (error) { status.textContent = error.message; }
  }
  card.querySelector('form').addEventListener('submit', async event => {
    event.preventDefault();
    const button = card.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      const request = call('save_autologin', [user.value.trim(), password.value]);
      password.value = '';
      await request;
      status.textContent = 'Đã lưu. DEM sẽ tự đăng nhập lại khi cần lấy phiên.';
    } catch (error) { status.textContent = error.message; }
    finally { password.value = ''; button.disabled = false; }
  });
  card.querySelector('#wmsAutoRemove').addEventListener('click', async () => {
    password.value = '';
    try { await call('remove_autologin'); await refresh(); }
    catch (error) { status.textContent = error.message; }
  });
  dialog.addEventListener('close', () => { password.value = ''; });
  new MutationObserver(() => { if (dialog.open) refresh(); else password.value = ''; })
    .observe(dialog, {attributes:true, attributeFilter:['open']});
})();
