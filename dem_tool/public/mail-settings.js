(() => {
  'use strict';
  const dialog = document.getElementById('demSettings');
  const section = dialog?.querySelector('[data-section="email"]');
  if (!section) return;
  const card = document.createElement('article');
  card.className = 'settings-card';
  card.innerHTML = `<h4>Luồng báo cáo Gmail</h4>
    <p class="settings-muted">Chọn luồng riêng cho tài khoản Gmail đang kết nối. Thao tác này chưa gửi thư.</p>
    <form><label class="settings-field">Tháng báo cáo<input type="month" required></label>
    <button type="submit" class="btn outline">Tìm luồng Gmail</button></form>
    <p role="status"></p><div class="mail-thread-choices"></div>`;
  section.append(card);
  const month = card.querySelector('input');
  const status = card.querySelector('[role="status"]');
  const choices = card.querySelector('.mail-thread-choices');
  const now = new Date();
  month.value = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`;
  let busy = false;
  let generation = 0;
  function disable(value) {
    busy = value;
    card.querySelectorAll('button, input').forEach(el => { el.disabled = value; });
  }
  async function call(action, payload) {
    const response = await fetch('/desktop/api/mail_threads', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({args: [action, payload]})
    });
    const result = await response.json();
    if (!response.ok || result.ok === false) throw Error(result.message || result.error || 'Không đọc được luồng Gmail.');
    return result;
  }
  card.querySelector('form').addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !/^\d{4}-\d{2}$/.test(month.value)) return;
    const request = ++generation;
    const [year, mm] = month.value.split('-');
    disable(true);
    choices.replaceChildren();
    status.textContent = 'Đang tìm luồng Gmail…';
    try {
      const result = await call('list', {day: `01/${mm}/${year}`});
      if (request !== generation) return;
      status.textContent = `Gmail: ${result.data.sender} · ${result.data.choices.length} luồng`;
      result.data.choices.forEach(item => {
        const row = document.createElement('article');
        row.className = 'settings-card';
        for (const text of [item.subject, `Từ: ${item.from}`, `To: ${item.to}`, `CC: ${item.cc}`]) {
          const line = document.createElement('p');
          line.textContent = text;
          row.append(line);
        }
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn outline';
        button.textContent = 'Chọn luồng này';
        button.addEventListener('click', async () => {
          if (busy) return;
          const selection = generation;
          disable(true);
          try {
            const saved = await call('select', {choice: item.choice});
            if (selection !== generation) return;
            status.textContent = saved.message;
            choices.replaceChildren();
          } catch (error) {
            if (selection === generation) status.textContent = error.message;
          } finally { disable(false); }
        });
        row.append(button);
        choices.append(row);
      });
    } catch (error) {
      if (request === generation) status.textContent = error.message;
    } finally { disable(false); }
  });
  function clear() {
    generation += 1;
    choices.replaceChildren();
    status.textContent = '';
  }
  month.addEventListener('change', clear);
  dialog.addEventListener('close', clear);
})();
