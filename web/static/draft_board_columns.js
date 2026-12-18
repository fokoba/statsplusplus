/* Shared column layout for the live draft board and uploaded scouting pools. */
function draftedByText(pick) {
  if (!pick) return '—';
  var abbr = pick.team_abbr ||
    (typeof DRAFT_TEAM_ABBR !== 'undefined' && DRAFT_TEAM_ABBR[pick.tid]) || pick.team || '?';
  return abbr + ' (Rd ' + (pick.round || '?') + '.' + (pick.pick || '?') +
    ', ' + (pick.overall || '?') + ' OVR)';
}
function _isUnsignable(p) {
  return p.bonus_verdict === 'Unsignable' ||
    String(p.bonus_ask_raw || p.ask || '').trim().toLowerCase().indexOf('impos') === 0;
}
function draftBoardHeader(view, options) {
  options = options || {};
  var DRAFT_SHOW_DD = !!options.showDraftDay;
  var DRAFT_DEFENSIVE_PATHS_ENABLED = !!options.pathsEnabled;
  var currentPosFilter = options.pathPosition || '';
  var html;
  var base = '<th class="dd-cmp-th" title="Compare">⚖</th><th data-sort="num">Rk</th><th data-sort="str">Pos</th><th data-sort="str" class="left">Name</th>' +
    '<th data-sort="num">Age</th><th data-sort="str" class="left drafted-by" title="Selecting team, round, pick within the round, and overall selection from the live draft. A dash means no selection is recorded.">Drafted By</th><th data-sort="num" title="Relative fair-value round under your model: full-pool surplus-value rank grouped by the number of teams. Fixed across filters; not a prediction of when the player will be selected.">Value Round</th>' +
    '<th data-sort="num" title="Stock Falsone web-board surplus rank, grouped into rounds across the full pool. Independently calibrated from the same scouting and league data. Not his CLI draft-value rank or ExpRd forecast.">Falsone Web Rd</th>' +
    '<th data-sort="num" title="Falsone Web Rd minus your Value Round. Green +2 means your model ranks the player two rounds earlier; red -2 means two rounds later.">Round Diff</th>' +
    '<th data-sort="num" title="Overall rank from the OSA draft pipeline, including position-filtered lists. Duplicate entries for the same player use their average rank. Only players in this year’s draft pool are matched.">OSA Rk</th>' +
    '<th data-sort="str">Lvl</th><th data-sort="num">Ovr</th><th data-sort="num">Pot</th><th data-sort="str">FV</th>' +
    '<th data-sort="num" title="Observed tool development. Hover for actual report dates and individual gains or declines; not a failure forecast.">DEV</th>' +
    (DRAFT_SHOW_DD ? '<th data-sort="num" title="Potential as the board showed it on draft day (frozen — later model/ratings changes do not move it). Reconstructed with the earlier model for drafts that predate the snapshot.">DD Pot</th>' +
    '<th data-sort="num" title="FV as the board showed it on draft day (frozen)">DD FV</th>' +
    '<th data-sort="num" title="Expected draft round on draft day (POT rank in the pool, frozen)">DD ExpRd</th>' : '') +
    '<th data-sort="num" title="Risk-adjusted surplus value over 6 years of team control. Hover cells for raw (undiscounted) value.">$Val</th>' +
    '<th data-sort="num" title="One-time signing bonus demand from the uploaded draft pool export (DEM column). &#39;Slot&#39; = will sign for the pick&#39;s assigned slot bonus — shown as an estimated $ cost from the slot-value curve, NOT free; &#39;Impos.&#39; = will not sign for any realistic bonus.">Bonus Ask</th>' +
    (DRAFT_SHOW_DD ? '<th data-sort="num" title="0-100 bang-for-buck score: 100 * (1 - ask/surplus), using the estimated slot cost for &#39;Slot&#39; asks. A $10 ask against $100K surplus scores ~100 (barely gives up any value); a $75K ask against $100K surplus scores 25 (gives up 3/4 the value). Unsignable = 0. Blank = no ask on file.">Bonus Value</th>' : '') +
    '<th data-sort="str">Acc</th>' +
    '<th data-sort="str" class="col-sep" title="Estimated next-year development risk where calibrated, not lifetime failure odds. Incomplete evidence uses a fallback estimate.">Risk</th>' +
    '<th data-sort="str" title="Heuristic summary of development risk, scouting accuracy, readiness and makeup; not a calibrated success probability">Conf</th>' +
    '<th data-sort="str">Loy</th><th data-sort="str">Greed</th>' +
    '<th data-sort="str" class="left" title="Real OOTP personality Type where scouted, otherwise this app\'s own trait-combo inference (with a confidence tier) — see Personality Notes column for the raw trait breakdown">Type</th>' +
    '<th data-sort="str" class="left">Notes</th>' +
    '<th data-sort="str">Best Pos</th><th data-sort="num">Grade</th>' +
    '<th data-sort="num" title="Composite computed using vs-LHP/vs-LHB split tool ratings where available">Comp vL</th>' +
    '<th data-sort="num" title="Composite computed using vs-RHP/vs-RHB split tool ratings where available">Comp vR</th>' +
    '<th data-sort="str">Platoon</th>' +
    '<th data-sort="str">Skill</th><th data-sort="num" title="0 = perfectly balanced across core tools, 100 = one standout carrying tool">Bal</th>' +
    '<th data-sort="num" title="-100 to 100: how well this player\'s skills match your home park\'s factors">Park Fit</th>' +
    '<th data-sort="num" title="Value minus expected cost for this season only">Cur Yr $</th>' +
    '<th data-sort="num" title="Value minus expected cost for next season">Next Yr $</th>' +
    '<th data-sort="num" title="Summed value minus expected cost across the next 3 seasons">3-Yr $</th>' +
    '<th data-sort="num" title="Best single projected year at his expected grade">Peak Yr $</th>';
  if (DRAFT_DEFENSIVE_PATHS_ENABLED && isDefensivePathPosition(currentPosFilter)) {
    base=base.replace(/(<th[^>]*>DEV<\/th>)/,'$1'+pathHeader(currentPosFilter));
  }
  if (view === 'hit') {
    html = '<tr>' + base +
      '<th data-sort="str">Bat</th><th data-sort="str">Thr</th>' +
      '<th data-sort="num" class="col-sep">Con</th><th data-sort="num">Gap</th><th data-sort="num">Pow</th>' +
      '<th data-sort="num">Eye</th><th data-sort="num">Spd</th>' +
      '<th data-sort="num" class="col-sep" title="Simple weighted average of Contact/Gap/Power/Eye only (no defense/speed/transforms), using position weights renormalized to just those four tools. Current/Potential.">Bat OVR</th>' +
      '<th data-sort="num" title="Same simple weighted average, using vs-RHP split Contact/Gap/Power/Eye">Bat vR</th>' +
      '<th data-sort="num" title="Same simple weighted average, using vs-LHP split Contact/Gap/Power/Eye">Bat vL</th>' +
      '<th data-sort="num" class="col-sep">C</th><th data-sort="num">1B</th><th data-sort="num">2B</th><th data-sort="num">3B</th>' +
      '<th data-sort="num">SS</th><th data-sort="num">LF</th><th data-sort="num">CF</th><th data-sort="num">RF</th>' +
      '<th data-sort="num" class="col-sep">IFR</th><th data-sort="num">IFA</th><th data-sort="num">OFR</th><th data-sort="num">OFA</th>' +
      '<th data-sort="num">CBlk</th><th data-sort="num">CFrm</th>' +
      '<th data-sort="str" class="col-sep">W/E</th><th data-sort="str">Lead</th><th data-sort="str">Int</th></tr>';
  } else if (view === 'pit') {
    html = '<tr>' + base +
      '<th data-sort="str">Thr</th>' +
      '<th data-sort="num" class="col-sep">Stf</th><th data-sort="num">Mov</th><th data-sort="num">Ctrl</th>' +
      '<th data-sort="str">Vel</th><th data-sort="num">Stm</th>' +
      '<th data-sort="num" class="col-sep">FB</th><th data-sort="num">SI</th><th data-sort="num">CB</th>' +
      '<th data-sort="num">SL</th><th data-sort="num">CH</th><th data-sort="num">CUT</th>' +
      '<th data-sort="num">SPL</th><th data-sort="num">FRK</th><th data-sort="num">CC</th>' +
      '<th data-sort="num">SCR</th><th data-sort="num">KC</th><th data-sort="num">KN</th><th data-sort="num">#P</th>' +
      '<th data-sort="num" class="col-sep" title="Position-player potential: a pitcher listing can hide a premium defender or bat">C</th><th data-sort="num">1B</th><th data-sort="num">2B</th><th data-sort="num">3B</th>' +
      '<th data-sort="num">SS</th><th data-sort="num">LF</th><th data-sort="num">CF</th><th data-sort="num">RF</th>' +
      '<th data-sort="num" class="col-sep">IFR</th><th data-sort="num">IFA</th><th data-sort="num">OFR</th><th data-sort="num">OFA</th>' +
      '<th data-sort="num">CBlk</th><th data-sort="num">CFrm</th>' +
      '<th data-sort="str" class="col-sep">W/E</th><th data-sort="str">Lead</th><th data-sort="str">Int</th></tr>';
  } else {
    html = '<tr>' + base + '<th data-sort="str">Bat</th><th data-sort="str">Thr</th><th data-sort="num" class="col-sep" title="P(Contributor)">C%</th><th data-sort="num" title="P(Regular)">R%</th><th data-sort="num" title="P(All-Star)">AS%</th><th data-sort="num" title="Bust probability (1 - P(Contributor))">Bust%</th><th data-sort="str">Profile</th><th data-sort="str" class="col-sep" title="Value gap vs other GMs">ADP</th></tr>';
  }
  return html;
}

function fmtSurplus(val) {
  if (!val || val <= 0) return '—';
  if (val >= 100) return '$' + val.toFixed(0) + 'M';
  if (val >= 10) return '$' + val.toFixed(1) + 'M';
  if (val >= 1) return '$' + val.toFixed(1) + 'M';
  if (val >= 0.1) return '$' + Math.round(val * 1000) + 'K';
  if (val >= 0.01) return '$' + Math.round(val * 1000) + 'K';
  return '$' + (val * 1000).toFixed(1) + 'K';
}

function gradeClr(v) {
  if (v >= 70) return 'dg-elite';
  if (v >= 60) return 'dg-plus';
  if (v >= 50) return 'dg-avg';
  if (v >= 40) return 'dg-below';
  return 'dg-poor';
}

function adpLabel(label) {
  if (!label) return '';
  var cls = label === 'Sleeper' || label === 'Value' ? 'pos' : 'neg';
  return '<span class="' + cls + '" style="font-size:11px;font-weight:600">' + label + '</span>';
}
function gtd(v) { return '<td class="' + gradeClr(v) + '">' + v + '</td>'; }
function charClr(v) {
  if (!v) return '';
  var u = v.toUpperCase();
  if (u === 'VH' || u === 'EH') return 'dg-elite';
  if (u === 'H') return 'dg-plus';
  if (u === 'N' || u === 'NORMAL') return '';
  if (u === 'L') return 'dg-below';
  if (u === 'VL' || u === 'EL' || u === 'F') return 'dg-poor';
  return '';
}
function charClrGreed(v) {
  if (!v) return '';
  var u = v.toUpperCase();
  if (u === 'VL' || u === 'EL') return 'dg-elite';
  if (u === 'L') return 'dg-plus';
  if (u === 'N' || u === 'NORMAL') return '';
  if (u === 'H') return 'dg-below';
  if (u === 'VH' || u === 'EH') return 'dg-poor';
  return '';
}
function ctd(v, isGreed) { var c = isGreed ? charClrGreed(v) : charClr(v); return '<td' + (c ? ' class="' + c + '"' : '') + '>' + (v||'-') + '</td>'; }
function fvPill(v) { var n = parseInt(v); return '<span class="draft-pill dp-fv ' + gradeClr(n) + '">' + v + '</span>'; }
function charPill(v, isGreed) { var c = isGreed ? charClrGreed(v) : charClr(v); return '<span class="draft-pill dp-char ' + c + '">' + (v||'-') + '</span>'; }
function lvlPill(v) { return '<span class="draft-pill dp-lvl">' + v + '</span>'; }
function profilePill(oc, p) {
  if (!oc || !oc.thresholds) return '';
  var c = Math.round((oc.thresholds.Contributor||0)*100);
  var a = Math.round((oc.thresholds['All-Star']||0)*100);
  var bust = 100 - c;
  // Realization: how developed are their tools relative to ceiling?
  // Low realization = more uncertainty, shift toward "projection" labels
  var realization = (p && p.ovr && p.pot && p.pot > 0) ? p.ovr / p.pot : 0.5;
  var proven = realization >= 0.6;  // tools are well-developed
  var label, cls;
  if (proven && c >= 50 && a >= 25) { label = 'Safe Star'; cls = 'dp-prof-star'; }
  else if (!proven && a >= 25 && bust >= 40) { label = 'Boom/Bust'; cls = 'dp-prof-boom'; }
  else if (a >= 25 && proven) { label = 'Upside+'; cls = 'dp-prof-up'; }
  else if (a >= 25) { label = 'Projectn'; cls = 'dp-prof-up'; }
  else if (proven && c >= 50) { label = 'Safe'; cls = 'dp-prof-safe'; }
  else if (c >= 50) { label = 'Likely'; cls = 'dp-prof-safe'; }
  else if (bust >= 70) { label = 'Lottery'; cls = 'dp-prof-lot'; }
  else if (c >= 35 && a >= 15) { label = 'Upside'; cls = 'dp-prof-up'; }
  else if (c >= 35) { label = 'Steady'; cls = 'dp-prof-steady'; }
  else { label = 'Lottery'; cls = 'dp-prof-lot'; }
  return '<span class="draft-pill ' + cls + '">' + label + '</span>';
}
function bustPct(oc) {
  if (!oc || !oc.thresholds) return '-';
  return (100 - Math.round((oc.thresholds.Contributor||0)*100)) + '%';
}


var _RISK_PENALTY = {Low: 0, Medium: 15, High: 30, Extreme: 50};
function confidenceTier(p) {
  var score = 100;
  var reasons = [];
  var riskPen = _RISK_PENALTY[p.risk];
  if (riskPen) { score -= riskPen; reasons.push(p.risk + ' development risk (-' + riskPen + ')'); }
  var accUnc = (typeof _ACC_UNCERTAINTY !== 'undefined' && _ACC_UNCERTAINTY[p.acc] != null) ? _ACC_UNCERTAINTY[p.acc] : 0;
  var accPen = Math.round(accUnc * 20);
  if (accPen) { score -= accPen; reasons.push('Scouting Acc ' + p.acc + ' (-' + accPen + ')'); }
  if ((p.ovr || 0) < 42) { score -= 10; reasons.push('Long dev. horizon (-10)'); }
  if (typeof hasPersonalityConcern === 'function' && hasPersonalityConcern(p)) { score -= 15; reasons.push('Makeup concern (-15)'); }
  score = Math.max(0, Math.min(100, score));
  var tier = score >= 85 ? 'A' : score >= 70 ? 'B' : score >= 50 ? 'C' : score >= 30 ? 'D' : 'F';
  return {tier: tier, score: score, reasons: reasons};
}
function confidencePill(p) {
  var c = confidenceTier(p);
  var cls = c.tier === 'A' ? 'elite' : c.tier === 'B' ? 'good' : c.tier === 'C' ? 'mid' : c.tier === 'D' ? 'poor' : 'bad';
  var title = 'Confidence ' + c.tier + ' (' + c.score + '/100)' + (c.reasons.length ? ': ' + c.reasons.join(', ') : ' — no flagged concerns') +
    '. Combines development risk, scouting accuracy, current readiness and makeup. A heuristic summary, not a calibrated success probability.';
  return '<span class="gr-pill gr-pill-' + cls + '" title="' + title + '">' + c.tier + '</span>';
}
