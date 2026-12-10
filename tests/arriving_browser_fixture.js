(() => {
  const previous = window.fetch;
  const state = window.arrTestState = {rows:[],running:false,account:'offline-user',posts:0,calls:[]};
  window.fetch = async (url, options) => {
    if (!url.endsWith('/arriving')) return previous(url,options);
    const [action,payload] = JSON.parse(options.body).args; state.calls.push(action);
    if (action === 'add') for (const code of payload.codes) {
      if (!state.rows.some(row => row.code === code)) state.rows.push({id:code, code, asn:'',site:'',requested_site:payload.site,quality:payload.quality,carrier:payload.carrier,state:'pending',message:'Đã lưu'});
    }
    if (action === 'run') { state.running = true; state.rows.filter(r=>r.state!=='done').forEach(r=>r.state='submitting'); }
    if (action === 'stop') state.running = false;
    if (action === 'edit') state.rows.find(row=>row.id===payload.id).quality = payload.quality;
    if (action === 'remove') state.rows = state.rows.filter(row=>row.id!==payload.id);
    if (action === 'archive') state.rows = state.rows.filter(row=>row.state!=='done');
    return {ok:true,json:async()=>JSON.parse(JSON.stringify({...state,ok:true,message:action==='add'?'Đã lưu vào danh sách':''}))};
  };
})();
