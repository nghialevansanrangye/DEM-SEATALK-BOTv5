/* Presentation adapter: existing controls remain the owners of all operations. */
(() => {
  'use strict';
  const mode=document.getElementById('demMode'),main=document.querySelector('.main');
  if(!mode||!main)return;
  document.body.classList.add('dem-design');
  const nav=document.createElement('aside');nav.id='demNavigation';
  nav.innerHTML=`<div class="design-brand"><span>D</span><strong>DEM Workspace</strong></div>
    <nav aria-label="Chức năng DEM"><button data-mode="dem">▦ <span>DAM BF</span></button>
    <div class="design-nav-row"><button data-mode="qc">◇ <span>QC</span></button><button data-expand="qcLinks" aria-label="Mở chức năng QC" aria-expanded="true">⌄</button></div>
    <div id="qcLinks" class="design-subnav"><button data-mode="qc">Kiểm hàng QC</button><button id="designArriving">Arriving</button></div>
    <div class="design-nav-row"><button data-mode="chat">♧ <span>Chat Bot</span></button><button data-expand="chatLinks" aria-label="Mở chức năng Chat Bot" aria-expanded="false">⌄</button></div>
    <div id="chatLinks" class="design-subnav" hidden><p>Mở Chat Bot để tải chức năng</p></div></nav>
    <button id="designSettings">⚙ <span>Cài đặt</span></button>`;
  document.body.append(nav);
  function switchMode(value){if(mode.value!==value){mode.value=value;mode.dispatchEvent(new Event('change',{bubbles:true}));}sync();}
  nav.querySelectorAll('[data-mode]').forEach(b=>b.onclick=()=>switchMode(b.dataset.mode));
  nav.querySelectorAll('[data-expand]').forEach(b=>b.onclick=()=>{
    const target=document.getElementById(b.dataset.expand);target.hidden=!target.hidden;b.setAttribute('aria-expanded',String(!target.hidden));
    if(b.dataset.expand==='chatLinks'&&!target.hidden)switchMode('chat');
  });
  document.getElementById('designArriving').onclick=()=>{switchMode('qc');document.getElementById('qArriving')?.click();};
  document.getElementById('designSettings').onclick=()=>Array.from(document.querySelectorAll('.topbar button')).find(b=>b.textContent.includes('Cài đặt'))?.click();
  const heading=document.createElement('div');heading.className='design-heading';heading.innerHTML='<h1></h1><p></p>';main.querySelector('.topbar')?.after(heading);
  function sync(){nav.querySelectorAll('[data-mode]').forEach(b=>{b.classList.toggle('selected',b.dataset.mode===mode.value);b.setAttribute('aria-current',b.dataset.mode===mode.value?'page':'false');});heading.querySelector('h1').textContent=mode.value==='qc'?'Kiểm hàng QC':mode.value==='chat'?'Trợ lý DEM':'DAM BF';heading.querySelector('p').textContent=mode.value==='qc'?'Kiểm hàng · Phân loại · Nhập rổ':mode.value==='chat'?'Hội thoại và thao tác công việc':'Kiểm kê & xử lý hàng hóa';}
  mode.addEventListener('change',sync);sync();
  const commandList=document.getElementById('chatCommandList');
  function commands(){const target=document.getElementById('chatLinks');target.replaceChildren();commandList.querySelectorAll('section').forEach(section=>{const title=document.createElement('small');title.textContent=section.querySelector('h3')?.textContent||'';target.append(title);section.querySelectorAll('.cmd-item').forEach(card=>{const b=document.createElement('button');b.textContent=card.querySelector('.cmd-title')?.textContent||'';b.onclick=()=>{switchMode('chat');const search=document.getElementById('chatCommandSearch');search.value='';search.dispatchEvent(new Event('input'));card.scrollIntoView({block:'center'});const action=card.querySelector('.cmd-btn');if(card.querySelector('.cmd-form')?.hidden)action?.click();action?.focus();};target.append(b);});});}
  if(commandList){new MutationObserver(commands).observe(commandList,{childList:true});commands();}
  const qc=document.getElementById('nativeQc');if(!qc)return;
  qc.classList.add('design-cards');
  const toolbar=qc.querySelector('.review-table-toolbar'),rows=document.getElementById('qRows');
  const filters=document.createElement('div');filters.className='design-filters';
  for(const [key,label] of [['all','Tất cả'],['ready','Sẵn sàng'],['pending','Chưa đủ'],['error','Cần xử lý']]){const b=document.createElement('button');b.dataset.filter=key;b.textContent=label;b.onclick=()=>{active=key;decorate();};filters.append(b);}
  const views=document.createElement('div');views.className='design-views';
  for(const [key,label] of [['cards','▦'],['table','☷']]){const b=document.createElement('button');b.textContent=label;b.title=key==='cards'?'Dạng thẻ':'Dạng bảng';b.setAttribute('aria-label',b.title);b.onclick=()=>{qc.classList.toggle('design-cards',key==='cards');views.querySelectorAll('button').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));};b.setAttribute('aria-pressed',String(key==='cards'));views.append(b);}
  toolbar.prepend(filters);toolbar.append(views);let active='all';
  function decorate(){const groups=new Map();for(const row of rows.children){if(!row.dataset.awb||row.cells.length<8)continue;const cells=row.cells;const good=cells[5].textContent.includes('✓');const error=row.classList.contains('qError');let g=groups.get(row.dataset.awb)||{ready:true,error:false};g.ready=g.ready&&good;g.error=g.error||error;groups.set(row.dataset.awb,g);row.classList.toggle('design-selected',document.getElementById('qSelectedOrder')?.textContent.endsWith(row.dataset.awb));row.classList.toggle('design-pending',!good);}
    const counts={all:groups.size,ready:0,pending:0,error:0};for(const g of groups.values()){if(g.error)counts.error++;else if(g.ready)counts.ready++;else counts.pending++;}
    filters.querySelectorAll('button').forEach(b=>{const names={all:'Tất cả',ready:'Sẵn sàng',pending:'Chưa đủ',error:'Cần xử lý'};b.textContent=names[b.dataset.filter]+'  '+counts[b.dataset.filter];b.classList.toggle('selected',active===b.dataset.filter);});
    for(const row of rows.children){const g=groups.get(row.dataset.awb);row.classList.toggle('design-filtered',!!g&&active!=='all'&&(active==='error'?!g.error:active==='ready'?g.error||!g.ready:g.error||g.ready));}
  }
  new MutationObserver(decorate).observe(rows,{childList:true});decorate();
})();
