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
    <div id="qcLinks" class="design-subnav"><button data-mode="qc">Kiểm hàng QC</button></div>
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
  document.getElementById('designSettings').onclick=()=>Array.from(document.querySelectorAll('.topbar button')).find(b=>b.textContent.includes('Cài đặt'))?.click();
  const heading=document.createElement('div');heading.className='design-heading';heading.innerHTML='<h1></h1><p></p>';main.querySelector('.topbar')?.after(heading);
  function sync(){nav.querySelectorAll('[data-mode]').forEach(b=>{b.classList.toggle('selected',b.dataset.mode===mode.value);b.setAttribute('aria-current',b.dataset.mode===mode.value?'page':'false');});heading.querySelector('h1').textContent=mode.value==='qc'?'Kiểm hàng QC':mode.value==='chat'?'Trợ lý DEM':'DAM BF';heading.querySelector('p').textContent=mode.value==='qc'?'Kiểm hàng · Phân loại · Nhập rổ':mode.value==='chat'?'Hội thoại và thao tác công việc':'Kiểm kê & xử lý hàng hóa';}
  mode.addEventListener('change',sync);sync();
  const commandList=document.getElementById('chatCommandList');
  function commands(){const target=document.getElementById('chatLinks');target.replaceChildren();commandList.querySelectorAll('section').forEach(section=>{const title=document.createElement('small');title.textContent=section.querySelector('h3')?.textContent||'';target.append(title);section.querySelectorAll('.cmd-item').forEach(card=>{const b=document.createElement('button');b.textContent=card.querySelector('.cmd-title')?.textContent||'';b.onclick=()=>{switchMode('chat');const search=document.getElementById('chatCommandSearch');search.value='';search.dispatchEvent(new Event('input'));card.scrollIntoView({block:'center'});const action=card.querySelector('.cmd-btn');if(card.querySelector('.cmd-form')?.hidden)action?.click();action?.focus();};target.append(b);});});}
  if(commandList){new MutationObserver(commands).observe(commandList,{childList:true});commands();}
  document.getElementById('chatLinks').addEventListener('click',event=>{
    const button=event.target.closest('button');if(!button||!commandList)return;
    const cards=Array.from(commandList.querySelectorAll('.cmd-item'));
    const chosen=cards.find(card=>card.querySelector('.cmd-title')?.textContent===button.textContent);
    cards.forEach(card=>card.classList.toggle('design-active-command',card===chosen));
    document.getElementById('workspaceChat')?.classList.toggle('design-has-command',!!chosen);
    if(chosen)chosen.scrollIntoView({block:'nearest'});
  });
  const qc=document.getElementById('nativeQc');if(!qc)return;
  qc.classList.add('design-cards');
  const feedback=document.getElementById('qScanFeedback');let feedbackTimer;
  if(feedback)new MutationObserver(()=>{
    clearTimeout(feedbackTimer);
    if(!feedback.hidden)feedbackTimer=setTimeout(()=>{feedback.hidden=true;},4500);
  }).observe(feedback,{childList:true});
  const toolbar=qc.querySelector('.review-table-toolbar'),rows=document.getElementById('qRows');
  const filters=document.createElement('div');filters.className='design-filters';
  for(const [key,label] of [['all','Tất cả'],['ready','Sẵn sàng'],['pending','Chưa đủ'],['error','Cần xử lý']]){const b=document.createElement('button');b.dataset.filter=key;b.textContent=label;b.onclick=()=>{active=key;decorate();};filters.append(b);}
  const views=document.createElement('div');views.className='design-views';
  for(const [key,label] of [['cards','▦'],['table','☷']]){const b=document.createElement('button');b.dataset.view=key;b.textContent=label;b.title=key==='cards'?'Dạng thẻ':'Dạng bảng';b.setAttribute('aria-label',b.title);b.onclick=()=>{if(active==='pending')return;preferredView=key;syncView();};views.append(b);}
  toolbar.prepend(filters);toolbar.append(views);let active='all',preferredView='cards';
  function syncView(){
    const locked=active==='pending',view=locked?'cards':preferredView;
    qc.classList.toggle('design-cards',view==='cards');
    views.querySelectorAll('button').forEach(b=>{b.disabled=locked&&b.dataset.view==='table';b.setAttribute('aria-pressed',String(b.dataset.view===view));});
  }
  let previous=new Map(),lastCounts={},positions=new Map();
  const reduced=()=>matchMedia('(prefers-reduced-motion: reduce)').matches;
  function fly(awb,state){
    if(reduced()||rootHidden())return;
    const from=positions.get(awb),to=filters.querySelector('[data-filter="'+state+'"]')?.getBoundingClientRect();
    if(!from||!to)return;
    const parcel=document.createElement('div');parcel.className='design-parcel '+state;parcel.textContent=state==='error'?'!':'✓';parcel.setAttribute('aria-hidden','true');
    Object.assign(parcel.style,{left:from.x+'px',top:from.y+'px'});document.body.append(parcel);
    const animation=parcel.animate([{transform:'scale(1)',opacity:1},{transform:'translate('+(to.x-from.x)+'px,'+(to.y-from.y)+'px) scale(.35)',opacity:0}],{duration:650,easing:'cubic-bezier(.22,.7,.25,1)'});
    animation.onfinish=()=>parcel.remove();
  }
  function rootHidden(){return qc.hidden||document.hidden;}
  function decorate(){
    syncView();
    const groups=new Map(),selected=document.getElementById('qSelectedOrder')?.textContent||'';
    for(const row of rows.children){
      if(!row.dataset.awb||row.cells.length<8)continue;
      const cells=row.cells,good=cells[5].textContent.includes('✓'),error=row.classList.contains('qError');
      const g=groups.get(row.dataset.awb)||{ready:true,error:false};g.ready=g.ready&&good;g.error=g.error||error;groups.set(row.dataset.awb,g);
      row.classList.toggle('design-selected',selected.endsWith(row.dataset.awb));row.classList.toggle('design-pending',!good);row.classList.toggle('design-checked',good);
      if(!cells[6].querySelector('.design-quality')){
        const parts=cells[6].textContent.split(' / ');cells[6].replaceChildren();
        for(const part of parts){const badge=document.createElement('span'),dame=/^(WH|3PL|DAME):/i.test(part);badge.className='design-quality '+(dame?'dame':/^GOOD:/i.test(part)?'good':'');badge.textContent=dame?'Dame · '+part:part;cells[6].append(badge);}
      }
    }
    const counts={all:groups.size,ready:0,pending:0,error:0},states=new Map();
    for(const [awb,g] of groups){const state=g.error?'error':g.ready?'ready':'pending';counts[state]++;states.set(awb,state);if(previous.has(awb)&&previous.get(awb)!==state)fly(awb,state);}
    filters.querySelectorAll('button').forEach(b=>{
      const names={all:'Tất cả',ready:'Sẵn sàng',pending:'Chưa đủ',error:'Cần xử lý'},key=b.dataset.filter;
      let badge=b.querySelector('.design-count');if(!badge){b.textContent=names[key]+' ';badge=document.createElement('span');badge.className='design-count';b.append(badge);}
      badge.textContent=counts[key];b.classList.toggle('selected',active===key);
      if(lastCounts[key]!==undefined&&lastCounts[key]!==counts[key]&&!reduced())badge.animate([{transform:'translateY(0) scale(1)'},{transform:'translateY(-5px) scale(1.25)'},{transform:'translateY(0) scale(1)'}],{duration:420,easing:'ease-out'});
    });
    qc.classList.toggle('design-pending-view',active==='pending');
    qc.classList.toggle('design-ready-view',active!=='pending');
    for(const row of rows.children){const state=states.get(row.dataset.awb);row.classList.toggle('design-filtered',!!state&&active!=='all'&&state!==active);}
    const visible=Array.from(rows.children).filter(r=>!r.hidden&&!r.classList.contains('design-filtered'));
    const focus=visible.find(r=>r.classList.contains('design-selected')&&r.classList.contains('design-pending'))||visible.find(r=>r.classList.contains('design-pending'));
    for(const row of rows.children)row.classList.toggle('design-focus-card',active==='pending'&&row===focus);
    positions=new Map();for(const row of visible){const r=row.getBoundingClientRect();if(r.width)positions.set(row.dataset.awb,{x:r.x+r.width/2,y:r.y+25});}
    previous=states;lastCounts=counts;
  }
  new MutationObserver(decorate).observe(rows,{childList:true});
  const selectedNode=document.getElementById('qSelectedOrder');if(selectedNode)new MutationObserver(decorate).observe(selectedNode,{childList:true});
  decorate();
})();
