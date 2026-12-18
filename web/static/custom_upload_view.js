/* Same draft columns and formatting; every scouting value belongs to this upload. */
var _ACC_UNCERTAINTY = {VH:0,H:0.35,A:0.5,M:0.5,L:0.75,VL:1,EL:1,F:1};
function hasPersonalityConcern(p) {
  return !!p.personality_filter_concern || _isUnsignable(p);
}
(function () {
  'use strict';
  var table = document.getElementById('custom-upload-table');
  if (!table) return;
  var toggle = document.getElementById('cu-draft-view');
  var payload = JSON.parse(document.getElementById('cu-player-data').textContent);
  var players = new Map(payload.map(function (p) { return [String(p.pid), p]; }));
  var originalHead = table.tHead;
  var rows = Array.from(table.tBodies[0].rows);
  var originals = new Map(rows.map(function (r) { return [r, Array.from(r.cells)]; }));
  var currentLayout = '';
  var scope = document.querySelector('.cu-draft-tools').dataset.draftScope;
  var storageKey = 'statspp_custom_draft_view_' + scope;
  try { toggle.checked = localStorage.getItem(storageKey) === 'yes'; } catch (e) { /* Optional. */ }

  window.cuRefreshOsaRanks = async function () {
    try {
      var response = await fetch('/api/draft-osa-ranks', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({player_ids:Array.from(players.keys())}), cache:'no-store'
      });
      if (!response.ok) return;
      var data = await response.json();
      if (!data.ranks || data.error) return;
      players.forEach(function(p,pid){p.draft.osa_rank=data.ranks[pid] == null ? null : data.ranks[pid];});
      var index=Array.from(table.tHead.rows[0].cells).findIndex(function(th){return th.textContent.trim()==='OSA Rk';});
      if (index >= 0) rows.forEach(function(row){
        var rank=players.get(row.dataset.pid).draft.osa_rank;
        row.cells[index].textContent=rank == null ? '—' : rank;
        row.cells[index].dataset.sortValue=rank == null ? 9999 : rank;
      });
    } catch (e) { /* Keep the upload's existing ranks when refresh is unavailable. */ }
  };

  function missing(message) {
    return '<span class="text-dim" title="' + pathEscape(message) + '">—</span>';
  }
  function text(v) { return v == null || v === '' ? '—' : pathEscape(v); }
  function rating(v) {
    return v == null ? '—' : '<span class="' + gradeClr(v) + '">' + text(v) + '</span>';
  }
  function money(v) { return v == null ? '—' : fmtSurplus(v / 1000000); }
  function notes(p) {
    var buffs=(p.buffs || []).map(text).join(', ');
    var concerns=(p.concerns || []).map(text).join(', ');
    return (buffs ? '<span class="buff">'+buffs+'</span>' : '') +
      (concerns ? '<span class="concern">'+concerns+'</span>' : '') || '<span class="text-dim">—</span>';
  }
  function cells(p, view, pathPosition) {
    var d = p.draft || {}, t = d.tools || {}, f = d.field || {};
    var scouting = Object.assign({}, p, {ovr:p.composite_score, pot:p.true_ceiling,
      personality_type_class:p.personality_class});
    var thresholds = d.outcome && d.outcome.thresholds || {};
    var pair = function (v) { return v == null ? '—' : rating(v[1]); };
    var noHistory = missing('A single scouting export cannot establish a development trend.');
    var noStock = missing('Requires an independent Falsone calculation for this uploaded scouting pool; live-board grades are not substituted.');
    var values = {
      'Rk':text(d.rank), 'Pos':text(d.pos), 'Age':text(p.age),
      'Drafted By':text(draftedByText(window.cuDraftPicksById && window.cuDraftPicksById.get(String(p.pid)))),
      'Value Round':d.model_round ? 'Rd' + d.model_round : '—',
      'Falsone Web Rd':noStock, 'Round Diff':noStock, 'OSA Rk':text(d.osa_rank),
      'Lvl':lvlPill(d.type), 'Ovr':rating(p.composite_score), 'Pot':rating(p.true_ceiling),
      'FV':fvPill(p.fv), 'DEV':noHistory,
      'DD Pot':missing('Frozen draft-day values are not supplied by this upload.'),
      'DD FV':missing('Frozen draft-day values are not supplied by this upload.'),
      'DD ExpRd':missing('Frozen draft-day values are not supplied by this upload.'),
      '$Val':money(p.surplus), 'Bonus Ask':text(p.ask),
      'Bonus Value':missing('No upload-specific slot-cost estimate is available.'),
      'Acc':charPill(p.acc), 'Risk':text(p.risk), 'Conf':confidencePill(scouting),
      'Loy':charPill(d.loy), 'Greed':charPill(d.greed, true),
      'Type':'<span class="ptype-' + pathEscape(p.personality_class) + '" title="' +
        pathEscape(p.personality_evidence) + '">' + text(p.personality_type) + '</span>',
      'Notes':notes(p),
      'Best Pos':text(p.best_position), 'Grade':rating(p.best_position_grade),
      'Comp vL':rating(p.composite_vs_l), 'Comp vR':rating(p.composite_vs_r),
      'Platoon':text(p.platoon_strong_side), 'Skill':text(p.specialist_label),
      'Bal':text(p.specialist_score), 'Park Fit':text(p.park_fit),
      'Cur Yr $':money(p.current_year_surplus), 'Next Yr $':money(p.next_year_surplus),
      '3-Yr $':money(p.three_year_surplus), 'Peak Yr $':money(p.peak_surplus),
      'Bat':text(d.bats), 'Thr':text(d.throws),
      'Profile':profilePill(d.outcome, scouting), 'Bust%':bustPct(d.outcome),
      'ADP':missing('A selection forecast is not inferred from one uploaded pool.'),
      'W/E':charPill(d.we), 'Lead':charPill(d.lead), 'Int':charPill(d.int),
      'IFR':rating(f.ifr), 'IFA':rating(f.ifa), 'OFR':rating(f.ofr), 'OFA':rating(f.ofa),
      'CBlk':rating(f.cblk), 'CFrm':rating(f.cfrm)
    };
    [['C%','Contributor'],['R%','Regular'],['AS%','All-Star']].forEach(function(v){
      values[v[0]] = thresholds[v[1]] == null ? '—' : Math.round(thresholds[v[1]] * 100) + '%';
    });
    if (view === 'hit') {
      var bat = d.batting_tools || t;
      values.Con=pair(bat.con); values.Gap=pair(bat.gap); values.Pow=pair(bat.pow); values.Eye=pair(bat.eye);
      values.Spd=rating(t.spd);
      values['Bat OVR']=rating(p.batting_composite_ovr)+'/'+rating(p.batting_composite_pot);
      values['Bat vR']=rating(p.batting_composite_vr); values['Bat vL']=rating(p.batting_composite_vl);
    } else if (view === 'pit') {
      values.Stf=pair(t.stf); values.Mov=pair(t.mov); values.Ctrl=pair(t.ctrl);
      values.Vel=text(t.vel); values.Stm=rating(t.stm); values['#P']=text(t.num_pitches);
      var pitches=t.pitches || {}, aliases={CUT:'CT',SPL:'SP',FRK:'FO',SCR:'SC'};
      ['FB','SI','CB','SL','CH','CUT','SPL','FRK','CC','SCR','KC','KN'].forEach(function(k){
        values[k]=rating(pitches[aliases[k] || k]);
      });
    }
    Object.keys(d.defense || {}).forEach(function(pos){values[pos]=rating(d.defense[pos]);});
    var path = p.defensive_paths && p.defensive_paths[pathPosition];
    if (path) {
      values['Path Fit']=text(path.score); values[pathPosition+' Now']=rating(path.current);
      values[pathPosition+' Pot']=rating(path.trained); values['Early Window']=pathWindow(path.runway,path.ready_now);
      values['C Blocking']=rating(path.blocking); values['C Framing']=rating(path.framing); values['C Arm']=rating(path.arm);
      values['Training Route']=pathRouteBadge(path);
    }
    return values;
  }

  window.cuSetDraftView = function () {
    try { localStorage.setItem(storageKey, toggle.checked ? 'yes' : 'no'); } catch (e) { /* Optional. */ }
    cuFilterResults();
  };
  window.cuSetDraftPosition = function (position) {
    var pos=document.getElementById('cu-pos-filter');
    var type=document.getElementById('cu-type-filter');
    var path=document.getElementById('cu-path-filter');
    pos.value=''; type.value='';
    if (path) path.value='';
    if (position==='hit' || position==='pit') type.value=position==='hit'?'hitter':'pitcher';
    else if (path && isDefensivePathPosition(position)) path.value=position;
    else if (position) {
      var bucket=position==='LF/RF'?'COF':position;
      // Keep an empty position actionable even if this upload has no such bucket.
      if (!Array.from(pos.options).some(function(o){return o.value===bucket;})) pos.add(new Option(bucket,bucket));
      pos.value=bucket;
    }
    cuFilterResults();
  };
  window.cuMatchesDraftPath = function (pid, position) {
    return isDefensiveCandidate(players.get(String(pid)),position,DEFENSIVE_LONG_SHOTS);
  };
  function updatePositionControls(position,type,path) {
    document.getElementById('cu-draft-positions').hidden=!toggle.checked;
    var selected=path && !position && !type ? path : !path && position && !type ?
      (position==='COF'?'LF/RF':position) : !path && !position ?
      (type==='hitter'?'hit':type==='pitcher'?'pit':'') : null;
    document.querySelectorAll('#cu-draft-positions button').forEach(function(b){
      var active=b.dataset.pos===selected;
      b.classList.toggle('active',active); b.setAttribute('aria-pressed',String(active));
    });
    var options=document.getElementById('cu-draft-path-options');
    if (options) {
      options.hidden=!(toggle.checked && path);
      DEFENSIVE_LONG_SHOTS=document.getElementById('cu-path-long-shots').checked;
      DEFENSIVE_INCLUDE_OLDER=document.getElementById('cu-path-older').checked;
      document.getElementById('cu-draft-path-label').textContent=path+' training candidates';
      document.getElementById('cu-draft-path-target').textContent=path==='C'?
        'Target: 70 C / 65 blocking / 70 framing / 65 arm. ':path==='SS'?
        'Target: 70 SS / 70 IFR. ':'Target: 65+ CF / 70+ OFR (70/70 ideal). ';
    }
  }
  window.cuApplyDraftStyling = function () {
    var highlight=document.getElementById('cu-draft-personality').checked;
    rows.forEach(function(row){
      var p=players.get(row.dataset.pid), d=p.draft || {};
      var concern=hasPersonalityConcern(p);
      var positive=p.personality_class === 'pos' || /^(H|VH|EH)$/i.test(d.we || '') || /^(H|VH|EH)$/i.test(d.int || '');
      var dim=row.classList.contains('row-dim') || (highlight && concern);
      row.classList.toggle('draft-row',toggle.checked);
      row.classList.toggle('draft-pers-dim',toggle.checked && dim);
      row.classList.toggle('draft-pers-highlight',toggle.checked && !concern && !dim &&
        (row.classList.contains('row-bold') || (highlight && positive)));
    });
  };
  window.cuEnsureDraftView = function () {
    var type = document.getElementById('cu-type-filter').value;
    var position = document.getElementById('cu-pos-filter').value;
    var pathControl = document.getElementById('cu-path-filter');
    var path = pathControl ? pathControl.value : '';
    updatePositionControls(position,type,path);
    var view = path ? 'hit' : type === 'pitcher' || ['SP','RP','CL'].includes(position) ? 'pit' : type === 'hitter' || position ? 'hit' : 'all';
    var layout = toggle.checked ? [view,path].join(':') : 'normal';
    if (layout === currentLayout) return;
    currentLayout = layout;
    table.classList.toggle('cu-draft-view',toggle.checked);
    document.getElementById('cu-draft-personality-control').hidden = !toggle.checked;
    document.getElementById('cu-draft-view-note').hidden = !toggle.checked;
    if (!toggle.checked) {
      if (table.tHead !== originalHead) table.replaceChild(originalHead, table.tHead);
      rows.forEach(function(row){row.replaceChildren.apply(row, originals.get(row)); table.tBodies[0].appendChild(row);});
      return;
    }
    var head = document.createElement('thead');
    // Uploaded pools have no frozen draft-day snapshot, like the main board's uploaded-pool view.
    head.innerHTML = draftBoardHeader(view, {showDraftDay:false,
      pathsEnabled:!!pathControl,pathPosition:path});
    table.replaceChild(head, table.tHead);
    head.rows[0].cells[0].title = 'Track player; the same selection is retained in the standard view.';
    var headers = Array.from(head.rows[0].cells);
    rows.forEach(function(row){
      var p=players.get(row.dataset.pid), values=cells(p,view,path), saved=originals.get(row);
      row.replaceChildren.apply(row, headers.map(function(th,index){
        var label=th.textContent.trim();
        if (index===0) return saved[0];
        if (label==='Name') return saved[1];
        var td=document.createElement('td');td.className=th.className;
        if (label==='Notes') td.classList.add('pers-notes');
        if (label==='Training Route') td.classList.add('draft-path-route');
        if (label==='Risk' && p.risk==='Low') td.classList.add('pos');
        if (label==='Risk' && p.risk==='Extreme') td.classList.add('neg');
        td.innerHTML=values[label] == null ? '—' : values[label];
        if (label==='Rk') td.dataset.sortValue=p.draft.rank;
        else if (label==='Value Round') td.dataset.sortValue=p.draft.model_round;
        else if (label==='OSA Rk') td.dataset.sortValue=p.draft.osa_rank || 9999;
        else if (label==='$Val') td.dataset.sortValue=p.surplus || 0;
        return td;
      }));
    });
    rows.slice().sort(function(a,b){return players.get(a.dataset.pid).draft.rank-players.get(b.dataset.pid).draft.rank;})
      .forEach(function(row){table.tBodies[0].appendChild(row);});
    if (typeof initSort==='function') initSort(table);
  };
})();
