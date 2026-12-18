/* PPL C/CF/SS discovery. Never changes canonical positions or values. */
var DEFENSIVE_LONG_SHOTS = false;
var DEFENSIVE_INCLUDE_OLDER = false;
function pathInEarlyWindow(d) { return !!(d && (DEFENSIVE_INCLUDE_OLDER || d.ready_now || d.runway==null || d.runway>0)); }
function pathWindow(v,ready) { return v==null || (ready && v===0)?'—':v>0?String(v):'Later training'; }
function isDefensivePathPosition(pos) { return ['C','CF','SS'].indexOf(pos)>=0; }
function defensivePath(p, position) {
  return p && p.defensive_paths ? p.defensive_paths[position] : null;
}
function isDefensiveCandidate(p, position, includeLongShots) {
  var d = defensivePath(p, position);
  return !!(pathInEarlyWindow(d) && (d.primary || (includeLongShots && d.speculative)));
}
function pathEscape(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, function(c) {
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}
function pathGrade(v) { return v == null ? '—' : String(v); }
// Route = one compact tag (same badge style as DEV); readiness + every constraint on hover.
var PATH_ROUTE_CSS = {'Stronger foundation':'sched-ahead','Range-led lead':'sched-ahead',
  'Balanced foundation':'sched-observed','Young project':'sched-observed','Longer shot':'sched-behind'};
function pathRouteBadge(d) {
  var tip=[d.ready_now?'Meets the target now':d.readiness].concat(d.flags||[]).filter(Boolean)
    .map(function(s){return '• '+s;}).join('\n');
  var cls=d.ready_now?'sched-ahead':(PATH_ROUTE_CSS[d.tier]||'sched-observed');
  return '<span class="sched-badge '+cls+'" tabindex="0" title="'+pathEscape(tip)+'">'+
    pathEscape(d.tier)+((d.flags||[]).length?' <span class="draft-path-route-n">'+d.flags.length+'</span>':'')+'</span>';
}
function pathRouteCell(d) {
  return '<td class="left draft-path-route">'+pathRouteBadge(d)+'</td>';
}
function pathCounts(players, pos) {
  return {primary:players.filter(function(p){return isDefensiveCandidate(p,pos,false);}).length,
    extra:players.filter(function(p){var d=defensivePath(p,pos);return pathInEarlyWindow(d) && d.speculative;}).length,
    ready:players.filter(function(p){var d=defensivePath(p,pos);return d && d.ready_now;}).length};
}
function pathBadge(p) {
  return ['C','CF','SS'].map(function(pos){
    var d=defensivePath(p,pos);
    return isDefensiveCandidate(p,pos,false) ? ' <span class="draft-path-badge" title="'+pathEscape(d.explanation)+'">'+pos+' path</span>' : '';
  }).join('');
}
function toggleDefensiveLongShots(checked) {
  DEFENSIVE_LONG_SHOTS=checked;
  document.querySelectorAll('.defensive-long-shots').forEach(function(c){c.checked=checked;});
  if (isDefensivePathPosition(currentPosFilter)) applyDraftFilters();
  if (currentDraftIntelTab==='paths') renderDraftDefensivePaths();
}
function pathControls() {
  return '<label class="draft-path-toggle"><input type="checkbox" class="defensive-long-shots"'+
    (DEFENSIVE_LONG_SHOTS?' checked':'')+' onchange="toggleDefensiveLongShots(this.checked)"> Include longer shots</label> '+
    '<label class="draft-path-toggle"><input type="checkbox" class="defensive-older-candidates"'+(DEFENSIVE_INCLUDE_OLDER?' checked':'')+
    ' onchange="toggleDefensiveOlder(this.checked)"> Include older candidates</label>';
}
function toggleDefensiveOlder(checked) {
  DEFENSIVE_INCLUDE_OLDER=checked;
  document.querySelectorAll('.defensive-older-candidates').forEach(function(c){c.checked=checked;});
  if(isDefensivePathPosition(currentPosFilter))applyDraftFilters();
  if(currentDraftIntelTab==='paths')renderDraftDefensivePaths();
  if(currentDraftIntelTab==='scarcity')renderDraftScarcity();
}
function updateDefensiveFilterSummary() {
  var el=document.getElementById('draft-path-summary');
  if(!el)return;
  var pos=currentPosFilter;
  if(!DRAFT_DEFENSIVE_PATHS_ENABLED || !isDefensivePathPosition(pos)){el.style.display='none';return;}
  var counts=pathCounts(getAvailablePlayers(),pos);
  el.style.display='';
  el.innerHTML='<strong>'+pos+' training candidates</strong> · '+counts.primary+' primary paths · '+counts.extra+
    ' optional longer shots · '+counts.ready+' meet the target now. '+pathControls()+
    '<span class="text-dim"> Sorted by your overall rank. Includes pitchers and unreported position grades. '+
    (pos==='C'?'Elite target: 70 C / 65 blocking / 70 framing / 65 arm. ':'')+
    'Fit is not a success probability or a replacement for FV / $Val.</span>';
}
function pathHeader(position) {
  if(!isDefensivePathPosition(position))return '';
  if(position==='C')return '<th data-sort="num" title="75% catcher tool foundation + 15% exported C potential + 10% runway. Foundation: 45% framing / 35% blocking / 20% arm. Heuristic, not a probability.">Path Fit</th>'+
    '<th data-sort="num">C Now</th><th data-sort="num" title="Exported C potential with full experience on current tools; no lab gains assumed.">C Pot</th>'+
    '<th data-sort="num">C Blocking</th><th data-sort="num">C Framing</th><th data-sort="num">C Arm</th>'+
    '<th data-sort="num" title="Seasons before the conservative age-24 youth-focus horizon; not a lab cutoff or guaranteed successes.">Early Window</th><th class="left">Training Route</th>';
  var range=position==='CF'?'OFR':'IFR';
  return '<th data-sort="num" title="Heuristic: 50% range, 35% positional potential, 10% seasons before 24, 5% supporting tools. Not a probability. Unreported inputs leave fit unknown.">Path Fit</th>'+
    '<th data-sort="num">'+position+' Now</th><th data-sort="num" title="Exported fielding potential at this position with full experience on current tools; not the grade after hypothetical lab gains. A dash is unreported, not assumed incapable.">'+position+' Pot</th>'+
    '<th data-sort="num">'+range+'</th><th data-sort="num" title="Seasons before the conservative age-24 youth-focus horizon; older players can still improve.">Early Window</th>'+
    '<th class="left">Training Route</th>';
}
function pathCells(p,position) {
  var d=defensivePath(p,position);
  if(!d)return '<td>—</td>'.repeat(position==='C'?8:6);
  return '<td title="'+pathEscape(d.explanation)+'">'+pathGrade(d.score)+'</td><td>'+pathGrade(d.current)+'</td><td>'+pathGrade(d.trained)+
    '</td>'+(position==='C'?'<td>'+pathGrade(d.blocking)+'</td><td>'+pathGrade(d.framing)+'</td><td>'+pathGrade(d.arm)+'</td>':'<td>'+pathGrade(d.range)+'</td>')+
    '<td>'+pathWindow(d.runway,d.ready_now)+'</td>'+pathRouteCell(d);
}
function renderDraftDefensivePaths() {
  var el=document.getElementById('draft-intel-paths');if(!el)return;
  var available=getAvailablePlayers();
  var html='<p class="draft-path-explanation">Elite C target: 70 C / 65 blocking / 70 framing / 65 arm. CF target: 65+ CF / 70+ OFR (70/70 ideal). SS target: 70 SS / 70 IFR. '+
    'Includes pitchers and blank position grades; these are training paths, not promised future defenders. '+pathControls()+'</p>'+
    '<details class="draft-path-method"><summary>Selection rules and training assumptions</summary><p class="draft-path-explanation">'+
    '<strong>C Path:</strong> primary foundations have 55+ blocking, 55+ framing and 45+ arm; a standout alternative allows 50+ blocking/framing with 45+ arm and a 57.5+ weighted foundation. '+
    'Foundation = 45% framing + 35% blocking + 20% arm. Fit = 75% foundation + 15% C potential + 10% runway. '+
    'Optional projects need both blocking/framing 50+ and arm 45+ (40+ through age 19). No strong arm can bypass these blocking/framing floors. '+
    'C targets are conservative scouting guides, not proven engine cutoffs. Every tool gap is shown separately.</p><p class="draft-path-explanation">'+
    'A 60 CF / 70 OFR player is a borderline CF case. '+
    'Discovery scans every listed role: 65+ range opens a primary lead even without a position grade. '+
    '60+ range also qualifies with 50+ positional potential, or 45+ for ages 18 and under; young ungraded 60-range players are leads too. '+
    'Other 60-range players and young CF 40+/55-range projects are optional longer shots. '+
    'Current readiness requires position experience as well as range; candidates may need tool gains, position reps, or both.</p>'+
    '<p class="text-dim draft-path-explanation">Tables are sorted by your overall rank, like every other tab; Fit is shown for reference. Fit = 50% range + 35% exported positional potential + 10% runway + 5% supporting tools. '+
    'The 0–100 index is a transparent preference, not a calibrated probability. Age 24 is an early-focus guide, not a proven optimal age or a lab cutoff. Older players can still improve; use Include older candidates to review later trainees. Runway is a planning proxy, not seven guaranteed successful labs. '+
    'Position experience is separate from tool improvement; conversions without C/IF/OF experience need reps before lab eligibility can be assumed. '+
    'Blank current grades do not exclude a player; blank potential stays unknown and has no complete fit score. Left-handed throwers are excluded from C and SS. '+
    'Ranking excludes batting value; compare Bat Pot, FV and $Val before drafting. Pitcher FV / $Val still reflect the original pitching role, not a conversion valuation. A player can appear in multiple paths. '+
    '<a href="https://wiki.ootpdevelopments.com/index.php?title=OOTP_Baseball%3AScreens_and_Menus%2FPlayer_Development_Lab" target="_blank" rel="noopener">OOTP lab rules</a>.</p></details>';
  ['C','CF','SS'].forEach(function(pos){
    var counts=pathCounts(available,pos);
    // Same order as every other tab: your overall rank, best first.
    var rows=available.filter(function(p){return isDefensiveCandidate(p,pos,DEFENSIVE_LONG_SHOTS);}).sort(function(a,b){
      return (a.rank||9999)-(b.rank||9999);
    });
    html+='<h3>'+pos+' paths <span class="text-dim">· '+counts.primary+' primary · '+counts.extra+' longer shots · '+counts.ready+' target-ready now</span></h3>'+
      '<div class="draft-path-scroll"><table class="intel-table draft-path-table" data-path-position="'+pos+'"><thead><tr>'+
      '<th title="Your overall rank (same as the board)">Rk</th><th class="left">Player</th><th>Age</th><th>Listed</th><th>Fit</th><th>'+pos+' Now</th><th>'+pos+' Pot</th><th>'+ (pos==='C'?'Blocking':pos==='CF'?'OFR':'IFR')+
      '</th><th>'+(pos==='C'?'Framing':'Err')+'</th><th>Arm</th><th title="Seasons before the conservative age-24 youth-focus horizon, not a training cutoff">Early Window</th>'+
      '<th title="Points needed beyond exported position potential and current tools; not a program count">Needed gains<br>'+(pos==='C'?'C / Blk / Frm / Arm':'Pos / Range')+'</th><th>Bat Pot</th><th>FV</th><th>$Val</th><th class="left" title="Hover a tag for readiness and every constraint; the small number counts constraints.">Route</th></tr></thead><tbody>';
    rows.forEach(function(p,i){var d=defensivePath(p,pos);
      html+='<tr data-pid="'+p.pid+'"><td>'+(p.rank||'—')+'</td><td class="left"><a class="player-link" href="/player/'+p.pid+'">'+pathEscape(p.name)+'</a></td><td>'+p.age+
        '</td><td>'+pathEscape(p.pos)+'</td><td title="'+pathEscape(d.explanation)+'">'+pathGrade(d.score)+'</td><td>'+pathGrade(d.current)+
        '</td><td>'+pathGrade(d.trained)+'</td><td>'+pathGrade(pos==='C'?d.blocking:d.range)+'</td><td>'+pathGrade(pos==='C'?d.framing:d.error)+'</td><td>'+pathGrade(d.arm)+
        '</td><td>'+pathWindow(d.runway,d.ready_now)+'</td><td>'+(d.position_gap==null?'—':'+'+d.position_gap)+' / '+
        (pos==='C'?['blocking','framing','arm'].map(function(k){return '+'+d.tool_gaps[k];}).join(' / '):'+'+d.range_gap)+'</td><td>'+pathGrade(p.bat_pot)+'</td><td>'+pathEscape(p.fv_str)+
        '</td><td>'+fmtSurplus(p.surplus)+'</td>'+pathRouteCell(d)+'</tr>';
    });
    if(!rows.length)html+='<tr><td colspan="16" class="text-dim">No qualifying candidates remain.</td></tr>';
    html+='</tbody></table></div>';
  });
  el.innerHTML=html;
}

function renderDraftPrimeEra() {
  var el=document.getElementById('draft-intel-era');if(!el || !DRAFT_ERA_CONTEXT)return;
  var shares=DRAFT_ERA_CONTEXT.batting_index_shares || {};
  var mix=['contact','gap','power','eye'].map(function(k){return k+' '+((shares[k]||0)*100).toFixed(1)+'%';}).join(' · ');
  var rows=getAvailablePlayers().filter(function(p){return p.prime_environment;}).sort(function(a,b){return (b.bat_pot||0)-(a.bat_pot||0) || (b.surplus||0)-(a.surplus||0);});
  var h='<p class="draft-path-explanation"><strong>Current and potential batting index:</strong> '+pathEscape(mix)+'. Same balance as the active PPL tool-to-wOBA model. '+
    'Sorted by batting potential; full composites still include running and applicable fielding value.</p>'+
    '<p class="draft-path-explanation text-dim">Prime context uses the model\'s hitter peak age through four seasons later. Historical rates are equal-season averages relative to 1956 MLB, not predicted PPL results or player development odds. '+
    'Different draft ages reach their prime in different years. No future-era adjustment is added to FV, surplus or potential ratings.</p>'+
    '<div class="draft-path-scroll"><table class="intel-table"><thead><tr><th class="left">Player</th><th>Age</th><th>Listed</th><th>Bat Now</th><th>Bat Pot</th><th>FV</th><th>$Val</th><th>Prime Years</th><th>Coverage</th><th>R/G context</th><th>HR/PA context</th><th>BB/PA context</th><th>K/PA context</th></tr></thead><tbody>';
  rows.forEach(function(p){var d=p.prime_environment;
    function index(k){return d.indices[k]==null?'—':(100*d.indices[k]).toFixed(1)+'%';}
    h+='<tr data-pid="'+p.pid+'"><td class="left"><a class="player-link" href="/player/'+p.pid+'">'+pathEscape(p.name)+'</a></td><td>'+p.age+'</td><td>'+pathEscape(p.pos)+'</td><td>'+pathGrade(p.bat_ovr)+'</td><td>'+pathGrade(p.bat_pot)+'</td><td>'+pathEscape(p.fv_str)+'</td><td>'+fmtSurplus(p.surplus)+'</td><td>'+d.first_year+'–'+d.last_year+'</td><td>'+d.covered_seasons+'/'+d.requested_seasons+'</td><td>'+index('rpg')+'</td><td>'+index('hr_pa')+'</td><td>'+index('bb_pa')+'</td><td>'+index('k_pa')+'</td></tr>';
  });
  h+='</tbody></table></div><p class="draft-path-explanation text-dim">100% = the 1956 MLB rate; this describes the environment, not whether a player is better or worse. Source: <a href="https://www.retrosheet.org/gamelogs/index.html" target="_blank" rel="noopener">Retrosheet</a>. '+pathEscape(DRAFT_ERA_CONTEXT.attribution)+'</p>';
  el.innerHTML=h;
}
