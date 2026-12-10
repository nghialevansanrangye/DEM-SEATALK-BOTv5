'use strict';
window.openWmsManual = function () {
  if (document.getElementById('wmsManualDialog')) return;
  const dialog = document.createElement('dialog'); dialog.id = 'wmsManualDialog';
  const title = document.createElement('h2'); title.textContent = 'Dán cURL / Cookie WMS';
  const help = document.createElement('p');
  help.textContent = 'Dán Copy as cURL (Bash) hoặc chuỗi Cookie từ WMS đã đăng nhập. Phiên được lưu trên máy để bot sử dụng.';
  const input = document.createElement('textarea'); input.rows = 10; input.cols = 64;
  input.maxLength = 60000; input.autocomplete = 'off'; input.spellcheck = false;
  input.setAttribute('aria-label', 'cURL hoặc Cookie WMS');
  const message = document.createElement('p'); message.setAttribute('role', 'status');
  const save = document.createElement('button'); save.textContent = 'Kết nối WMS';
  const close = document.createElement('button'); close.textContent = 'Đóng';
  close.onclick = () => dialog.close();
  dialog.addEventListener('close', () => { input.value = ''; dialog.remove(); });
  save.onclick = async () => {
    if (!input.value.trim()) { message.textContent = 'Dán cURL hoặc Cookie trước.'; return; }
    save.disabled = true; message.textContent = 'Đang kiểm tra phiên WMS…';
    let text = input.value; input.value = '';
    try {
      const response = await fetch('/desktop/api/import_wms_session', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({args: [text]})
      });
      text = '';
      const result = await response.json();
      if (!response.ok || !result.ok) throw Error(result.error || 'Chưa kết nối được phiên WMS.');
      message.textContent = result.message;
      window.dispatchEvent(new Event('dem-wms-session-changed'));
    } catch (error) { message.textContent = error.message; }
    finally { text = ''; save.disabled = false; }
  };
  dialog.append(title, help, input, message, save, close);
  document.body.append(dialog); dialog.showModal(); input.focus();
};
