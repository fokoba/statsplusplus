function initScoutingTargets(league,date) {
  const key='scouting-targets:v1:'+league+':'+date;
  const table=document.getElementById('scouting-target-table');
  const org=document.getElementById('scout-org'),search=document.getElementById('scout-search');
  const hide=document.getElementById('scout-hide-requested'),status=document.getElementById('scout-status');
  const hideInternational=document.getElementById('scout-hide-international');
  const internationalKey='scouting-targets:hide-international:v1:'+league;
  try { hideInternational.checked=localStorage.getItem(internationalKey)!=='false'; } catch(e) {}
  const rows=Array.from(table.querySelectorAll('tbody tr'));
  let requested={};
  try { const saved=JSON.parse(localStorage.getItem(key)||'{}');if(saved && typeof saved==='object' && !Array.isArray(saved))requested=saved; } catch(e) {}
  function visibleRows(){return rows.filter(r=>!r.hidden);}
  function filter(){
    const term=search.value.trim().toLowerCase();
    rows.forEach(r=>{r.hidden=!!((org.value && r.dataset.org!==org.value) ||
      (term && !r.dataset.name.toLowerCase().includes(term)) || (hide.checked && requested[r.dataset.pid]) ||
      (hideInternational.checked && r.dataset.international==='true'));});
    const visible=visibleRows(),done=rows.filter(r=>requested[r.dataset.pid]).length;
    status.textContent=visible.length+' shown · '+rows.length+' league-wide targets · '+done+' requested';
    document.getElementById('scout-empty').hidden=visible.length>0;
  }
  table.querySelectorAll('.scout-requested').forEach(box=>{
    box.checked=!!requested[box.dataset.pid];
    box.addEventListener('change',()=>{
      if(box.checked)requested[box.dataset.pid]=true;else delete requested[box.dataset.pid];
      let saved=true;try{localStorage.setItem(key,JSON.stringify(requested));}catch(e){saved=false;}
      filter();if(!saved)status.textContent+=' · checks cannot be saved in this browser';
    });
  });
  org.addEventListener('change',()=>{
    const url=new URL(location.href);if(org.value)url.searchParams.set('team',org.value);else url.searchParams.delete('team');
    history.replaceState(null,'',url);filter();
  });
  search.addEventListener('input',filter);hide.addEventListener('change',filter);
  hideInternational.addEventListener('change',()=>{
    try { localStorage.setItem(internationalKey,String(hideInternational.checked)); } catch(e) {}
    filter();
  });
  document.getElementById('scout-copy').addEventListener('click',async()=>{
    // Follow the displayed sort order, not the initial surplus order.
    const names=Array.from(table.querySelectorAll('tbody tr')).filter(r=>!r.hidden).map(r=>r.dataset.name);
    try{await navigator.clipboard.writeText(names.join('\n'));status.textContent=names.length+' names copied';}
    catch(e){status.textContent='Copy unavailable; select the names directly from the table.';}
  });
  filter();
}
