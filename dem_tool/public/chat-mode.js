(() => {
  const panel = document.createElement('section');
  panel.id = 'workspaceChat';
  panel.hidden = true;
  panel.innerHTML = `<div class="chat-conversation"><header><div><h2>Chat Bot</h2><p>Nói việc bạn muốn làm; DEM sẽ hỏi thêm khi cần</p></div><button class="btn outline" id="chatClear">Xóa hội thoại</button></header><div id="chatMessages" role="log" aria-live="polite"></div><form id="chatComposer"><textarea id="chatText" rows="2" maxlength="512" placeholder="Bạn muốn DEM giúp gì? Enter để gửi" aria-label="Câu lệnh bot"></textarea><button class="btn primary" id="chatSend">Gửi</button></form></div><aside class="chat-commands"><h2>Chức năng</h2><input id="chatCommandSearch" placeholder="Tìm nhanh chức năng..." aria-label="Tìm chức năng"><p>Bấm để chạy ngay hoặc mở form chọn thông số.</p><div id="chatCommandList"></div></aside>`;
  document.querySelector('.main').append(panel);

  const el = id => panel.querySelector('#' + id);
  let busy = false;
  let loaded = false;
  let openForm = null;

  function todayIso() {
    const now = new Date();
    const y = now.getFullYear();
    const m = String(now.getMonth() + 1).padStart(2, '0');
    const d = String(now.getDate()).padStart(2, '0');
    return `${y}-${m}-${d}`;
  }

  function isoToDmy(iso) {
    if (!iso) return '';
    const [y, m, d] = iso.split('-');
    return y && m && d ? `${d}/${m}/${y}` : iso;
  }

  const ACTION_GROUPS = [
    {
      title: 'Phiếu Mail',
      items: [
        {
          title: 'Xuất đơn',
          desc: 'Tự xuất RI theo ngày, tách WH/SPX và nối vào cột Good (F/J).',
          keywords: 'don wh spx mail ri arrived xuat don',
          fields: [
            {name: 'date', label: 'Ngày đơn đến (Arrived Time)', type: 'date', defaultValue: todayIso, required: true},
            {
              name: 'route',
              label: 'Loại đơn',
              type: 'select',
              options: [
                {value: '', label: 'Cả WH và SPX'},
                {value: 'wh', label: 'Chỉ WH'},
                {value: 'spx', label: 'Chỉ SPX'},
              ],
            },
            {
              name: 'site',
              label: 'Kho',
              type: 'select',
              options: [
                {value: '', label: 'Cả hai kho (VNDB + VNDL)'},
                {value: 'VNDB', label: 'Chỉ VNDB'},
                {value: 'VNDL', label: 'Chỉ VNDL'},
              ],
            },
          ],
          build: v => ['đơn', v.route, v.site, isoToDmy(v.date)].filter(Boolean).join(' '),
        },
        {
          title: 'Tạo & Gửi mail WH',
          desc: 'Điền phiếu Excel VNDB/VNDL từ Sheets và xác nhận gửi email.',
          keywords: 'tao phieu gui mail wh xac nhan',
          fields: [],
          actions: [
            {label: '1. Tạo phiếu mail WH', primary: true, command: 'tạo phiếu gửi mail'},
            {label: '2. Xác nhận gửi mail WH', command: 'xác nhận gửi mail'},
          ],
        },
        {
          title: 'Đối soát & Gửi mail SPX',
          desc: 'Đối soát Excel mail SPX Đà Nẵng theo ngày và xác nhận reply all.',
          keywords: 'doi soat xac nhan gui mail spx handover',
          fields: [
            {name: 'date', label: 'Ngày đối soát (để trống = hôm nay)', type: 'date', defaultValue: ''},
          ],
          actions: [
            {
              label: '1. Đối soát mail SPX',
              primary: true,
              build: v => (v.date ? `đối soát SPX ${isoToDmy(v.date)}` : 'đối soát SPX'),
            },
            {label: '2. Xác nhận gửi mail SPX', command: 'xác nhận gửi mail SPX'},
          ],
        },
        {
          title: 'Tìm luồng mail',
          desc: 'Tìm luồng báo cáo trong Gmail (không cần gắn nhãn WH trước).',
          keywords: 'tim luong mail thread',
          fields: [
            {name: 'date', label: 'Ngày tìm (để trống = mặc định)', type: 'date', defaultValue: ''},
          ],
          build: v => (v.date ? `tìm luồng mail ${isoToDmy(v.date)}` : 'tìm luồng mail'),
        },
        {
          title: 'Chọn luồng mail',
          desc: 'Chọn một luồng từ kết quả tìm mail (chưa gửi thư).',
          keywords: 'chon luong mail id',
          fields: [
            {name: 'id', label: 'Mã luồng mail', placeholder: 'vd: 0123456789abcdef', required: true},
          ],
          build: v => `chọn luồng mail ${v.id.trim()}`,
        },
      ],
    },
    {
      title: 'Đối chiếu & Kho',
      items: [
        {
          title: 'Đối chiếu 2 kho (tại chat)',
          desc: 'Đối chiếu tồn VNDB và VNDL rồi hiển thị kết quả ngay tại ô chat.',
          keywords: 'xem gap doi chieu 2 kho chat',
          command: 'xem đối chiếu',
        },
        {
          title: 'Đối chiếu 1 kho (tại chat)',
          desc: 'Đối chiếu Google Sheets với WMS cho riêng VNDB hoặc VNDL tại chat.',
          keywords: 'xem doi chieu vndb vndl chat',
          fields: [
            {
              name: 'site',
              label: 'Chọn kho',
              type: 'select',
              options: [
                {value: 'VNDB', label: 'VNDB'},
                {value: 'VNDL', label: 'VNDL'},
              ],
            },
          ],
          build: v => `xem đối chiếu ${v.site}`,
        },
        {
          title: 'Tra tồn theo Location',
          desc: 'Kiểm tra tồn kho hiện tại tại một mã vị trí.',
          keywords: 'check loc kiem tra vi tri',
          fields: [
            {name: 'loc', label: 'Mã Location', placeholder: 'vd: VNDB-DWH-01-01-11-01', required: true},
          ],
          build: v => `check loc ${v.loc.trim().toUpperCase()}`,
        },
      ],
    },
    {
      title: 'Báo cáo RI & Putaway',
      items: [
        {
          title: 'Cập nhật RI vào Sheet',
          desc: 'Xuất RI theo ngày hoặc 7/30/90 ngày và thêm vào Google Sheet.',
          keywords: 'sheet cap nhat ri export',
          fields: [
            {
              name: 'site',
              label: 'Kho',
              type: 'select',
              options: [
                {value: 'ALL', label: 'Cả hai kho (ALL)'},
                {value: 'VNDB', label: 'VNDB'},
                {value: 'VNDL', label: 'VNDL'},
              ],
            },
            {
              name: 'period',
              label: 'Khoảng thời gian',
              type: 'select',
              options: [
                {value: '30 day', label: '30 ngày gần nhất'},
                {value: '7 day', label: '7 ngày gần nhất'},
                {value: '90 day', label: '90 ngày gần nhất'},
                {value: 'date', label: 'Theo 1 ngày cụ thể'},
              ],
            },
            {name: 'date', label: 'Nếu chọn Theo ngày:', type: 'date', defaultValue: todayIso},
            {name: 'filters', label: 'Điều kiện lọc thêm (tuỳ chọn)', placeholder: 'vd: Done=11/12/2026 Box=RIB00122'},
          ],
          build: v => {
            const when = v.period === 'date' ? isoToDmy(v.date) : v.period;
            return ['sheet', v.site, when, v.filters.trim()].filter(Boolean).join(' ');
          },
        },
        {
          title: 'Xem / Nhập lại Sheet theo ngày Done',
          desc: 'Xem trước hoặc khôi phục lại dữ liệu RI theo ngày Done lên Sheet.',
          keywords: 'xem nhap lai sheet restore',
          fields: [
            {
              name: 'mode',
              label: 'Chế độ',
              type: 'select',
              options: [
                {value: 'xem nhập lại sheet', label: 'Xem trước (chưa ghi Sheet)'},
                {value: 'nhập lại sheet', label: 'Nhập lại vào Sheet'},
              ],
            },
            {
              name: 'site',
              label: 'Kho',
              type: 'select',
              options: [
                {value: 'VNDL', label: 'VNDL'},
                {value: 'VNDB', label: 'VNDB'},
              ],
            },
            {
              name: 'period',
              label: 'Khoảng tìm RI',
              type: 'select',
              options: [
                {value: '7 day', label: '7 ngày'},
                {value: '30 day', label: '30 ngày'},
                {value: '90 day', label: '90 ngày'},
              ],
            },
            {name: 'done', label: 'Ngày Done', type: 'date', defaultValue: todayIso, required: true},
            {name: 'filters', label: 'Điều kiện thêm (tuỳ chọn)', placeholder: 'vd: Return=SPX'},
          ],
          build: v => [v.mode, v.site, v.period, `Done=${isoToDmy(v.done)}`, v.filters.trim()].filter(Boolean).join(' '),
        },
        {
          title: 'Putaway rổ (Rack)',
          desc: 'Putaway rổ theo SKU, số lượng và location của lượt cập nhật Sheet mới nhất.',
          keywords: 'rack putaway ro',
          fields: [
            {
              name: 'site',
              label: 'Kho',
              type: 'select',
              options: [
                {value: '', label: 'Tự nhận theo lượt mới nhất'},
                {value: 'VNDB', label: 'VNDB'},
                {value: 'VNDL', label: 'VNDL'},
              ],
            },
            {name: 'box', label: 'Mã rổ', placeholder: 'vd: RIB00302', required: true},
          ],
          build: v => ['rack', v.site, v.box.trim().toUpperCase()].filter(Boolean).join(' '),
        },
      ],
    },
    {
      title: 'Hệ thống',
      items: [
        {
          title: 'Trạng thái bot',
          desc: 'Xem chế độ nhận lệnh và kết quả kiểm tra gần nhất.',
          keywords: 'trang thai status',
          command: 'trạng thái',
        },
        {
          title: 'Khởi động lại bot',
          desc: 'Khởi động lại bot để nạp code đã cập nhật trên máy.',
          keywords: 'cap nhat khoi dong lai bot restart',
          command: 'cập nhật bot',
        },
        {
          title: 'Xem tất cả mẫu lệnh',
          desc: 'Hiển thị danh sách đầy đủ các câu lệnh dạng text.',
          keywords: 'tro giup help',
          command: 'trợ giúp',
        },
      ],
    },
  ];

  async function call(method, ...args) {
    const r = await fetch('/desktop/api/' + method, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({args}),
    });
    if (!r.ok) throw new Error('Không kết nối được bot · HTTP ' + r.status);
    const result = await r.json();
    if (result?.ok === false) throw new Error(result.message || result.error || 'Lệnh chưa hoàn tất');
    return result;
  }

  function text(parent, tag, value, className) {
    const n = document.createElement(tag);
    if (className) n.className = className;
    n.textContent = value;
    parent.append(n);
    return n;
  }

  function message(role, value) {
    const n = document.createElement('article');
    n.className = 'chat-bubble ' + role;
    text(n, 'strong', role === 'user' ? 'Bạn' : 'DEM Bot');
    text(n, 'p', value);
    el('chatMessages').append(n);
    n.scrollIntoView({block: 'nearest'});
    return n;
  }

  async function submitCommand(value) {
    const trimmed = String(value || '').trim();
    if (!trimmed || busy) return;
    busy = true;
    el('chatSend').disabled = true;
    el('chatClear').disabled = true;
    el('chatText').value = '';
    message('user', trimmed);
    const reply = message('bot', 'Đang xử lý…');
    reply.setAttribute('aria-busy', 'true');
    try {
      const result = await call('execute', trimmed);
      reply.querySelector('p').textContent = typeof result === 'string' ? result : result.message || 'Đã xử lý.';
      if (result.data?.rows?.length) {
        const box = document.createElement('div');
        box.className = 'chat-result';
        const table = document.createElement('table');
        const header = document.createElement('tr');
        for (const title of ['SKU', 'Sản phẩm', 'Vị trí', 'Số lượng']) text(header, 'th', title);
        table.append(header);
        for (const row of result.data.rows) {
          const tr = document.createElement('tr');
          for (const v of [row.sku, row.name, row.location, row.quantity]) text(tr, 'td', String(v ?? ''));
          table.append(tr);
        }
        box.append(table);
        reply.append(box);
      }
    } catch (error) {
      reply.classList.add('error');
      reply.querySelector('p').textContent = error.message;
    } finally {
      reply.removeAttribute('aria-busy');
      busy = false;
      el('chatSend').disabled = false;
      el('chatClear').disabled = false;
      if (!panel.hidden) reply.scrollIntoView({block: 'nearest'});
      if (!panel.hidden) el('chatText').focus({preventScroll: true});
    }
  }

  function closeOpenForm() {
    if (!openForm) return;
    openForm.form.hidden = true;
    openForm.button.classList.remove('active');
    openForm.card.classList.remove('is-open');
    openForm = null;
  }

  function buildQuickForm(item, button, card) {
    const form = document.createElement('form');
    form.className = 'cmd-form';
    form.hidden = true;
    const inputs = {};
    for (const f of item.fields || []) {
      const wrap = document.createElement('div');
      wrap.className = 'cmd-field';
      const label = text(wrap, 'label', f.label);
      let input;
      if (f.type === 'select') {
        input = document.createElement('select');
        for (const opt of f.options) {
          const option = document.createElement('option');
          option.value = opt.value;
          option.textContent = opt.label;
          input.append(option);
        }
      } else {
        input = document.createElement('input');
        input.type = f.type || 'text';
        if (f.placeholder) input.placeholder = f.placeholder;
        const def = typeof f.defaultValue === 'function' ? f.defaultValue() : f.defaultValue;
        if (def !== undefined) input.value = def;
        if (f.required) input.required = true;
      }
      const fieldId = 'cmd_' + Math.random().toString(36).slice(2, 9);
      input.id = fieldId;
      label.setAttribute('for', fieldId);
      wrap.append(input);
      form.append(wrap);
      inputs[f.name] = input;
    }
    const actions = document.createElement('div');
    actions.className = 'cmd-actions';

    function collect(builder = item.build) {
      const values = {};
      for (const [k, input] of Object.entries(inputs)) values[k] = input.value;
      return builder(values);
    }

    if (item.actions) {
      for (const action of item.actions) {
        const actionBtn = text(actions, 'button', action.label, action.primary ? 'primary' : '');
        actionBtn.type = 'button';
        actionBtn.onclick = () => {
          if (!form.reportValidity()) return;
          const cmd = action.command || collect(action.build);
          void submitCommand(cmd);
        };
      }
      form.onsubmit = e => e.preventDefault();
    } else {
      const runBtn = text(actions, 'button', 'Chạy lệnh', 'primary');
      runBtn.type = 'submit';
      const fillBtn = text(actions, 'button', 'Điền vào chat');
      fillBtn.type = 'button';
      form.onsubmit = e => {
        e.preventDefault();
        if (!form.reportValidity()) return;
        void submitCommand(collect());
      };
      fillBtn.onclick = () => {
        if (!form.reportValidity()) return;
        el('chatText').value = collect();
        el('chatText').focus();
      };
    }
    form.append(actions);
    button.onclick = () => {
      const wasOpen = openForm && openForm.form === form;
      closeOpenForm();
      if (!wasOpen) {
        form.hidden = false;
        button.classList.add('active');
        card.classList.add('is-open');
        openForm = {form, button, card};
        card.scrollIntoView({block: 'nearest', behavior: 'smooth'});
        const first = form.querySelector('input, select');
        if (first) first.focus();
      }
    };
    return form;
  }

  function loadCommands() {
    const list = el('chatCommandList');
    list.replaceChildren();
    openForm = null;
    let cardIndex = 0;
    for (const group of ACTION_GROUPS) {
      const section = document.createElement('section');
      text(section, 'h3', group.title);
      for (const item of group.items) {
        const card = document.createElement('div');
        card.className = 'cmd-item';
        card.style.animationDelay = Math.min(cardIndex * 18, 220) + 'ms';
        cardIndex += 1;
        card.dataset.search = `${group.title} ${item.title} ${item.desc} ${item.keywords || ''}`.toLocaleLowerCase();
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'cmd-btn';
        const head = document.createElement('div');
        head.className = 'cmd-head';
        text(head, 'span', item.title, 'cmd-title');
        text(head, 'span', item.command ? 'Chạy ngay' : 'Mở form', item.command ? 'cmd-badge instant' : 'cmd-badge');
        button.append(head);
        text(button, 'span', item.desc, 'cmd-desc');
        card.append(button);
        if (item.command) {
          button.onclick = () => {
            closeOpenForm();
            void submitCommand(item.command);
          };
        } else {
          card.append(buildQuickForm(item, button, card));
        }
        section.append(card);
      }
      list.append(section);
    }
    loaded = true;
  }

  el('chatCommandSearch').oninput = () => {
    const q = el('chatCommandSearch').value.trim().toLocaleLowerCase();
    for (const section of el('chatCommandList').children) {
      let visibleCount = 0;
      for (const card of section.querySelectorAll('.cmd-item')) {
        const match = !q || card.dataset.search.includes(q);
        card.hidden = !match;
        if (match) visibleCount += 1;
      }
      section.hidden = visibleCount === 0;
    }
  };

  el('chatComposer').onsubmit = e => {
    e.preventDefault();
    void submitCommand(el('chatText').value);
  };

  el('chatText').onkeydown = e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      el('chatComposer').requestSubmit();
    }
  };

  el('chatClear').onclick = async () => {
    if (busy) return;
    try {
      await call('clear_conversation');
      el('chatMessages').replaceChildren();
    } catch (error) {
      message('bot', error.message);
    }
  };

  const mode = document.getElementById('demMode');
  mode.addEventListener('change', () => {
    const active = mode.value === 'chat';
    document.body.classList.toggle('dem-chat-mode', active);
    panel.hidden = !active;
    if (active) {
      if (!loaded) loadCommands();
      el('chatText').focus({preventScroll: true});
    }
  });

  const initial = new URLSearchParams(location.search).get('mode');
  if (['chat', 'qc'].includes(initial)) {
    mode.value = initial;
    mode.dispatchEvent(new Event('change'));
  }
})();
