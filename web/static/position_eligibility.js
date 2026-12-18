/* Shared defensive screening, independent of role and financial valuation. */
var PositionEligibility = (function(){
  var order=['SS','CF','C','2B','3B','RF','LF','1B'];
  var labels={ready:'now',experience:'reps',training:'train',borderline:'borderline',scouting:'scout'};
  function esc(v){return String(v==null?'':v).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
  function badges(e){
    if(!e)return '';
    var html=order.filter(function(pos){return e.positions && e.positions[pos] && labels[e.positions[pos].state];}).map(function(pos){
      var d=e.positions[pos];
      var catcher=pos==='C'?' · Blocking '+(d.blocking==null?'—':d.blocking)+' / Framing '+(d.framing==null?'—':d.framing)+' / Arm '+(d.arm==null?'—':d.arm)+' · Elite target 70 C / 65 Blk / 70 Frm / 65 Arm':'';
      return '<span class="eligibility-badge eligibility-'+d.state+'" title="'+esc(d.label+' · Current '+(d.current==null?'unreported':d.current)+' / position potential '+(d.potential==null?'unreported':d.potential)+(d.range==null?'':' · range '+d.range)+catcher)+'">'+pos+' '+labels[d.state]+'</span>';
    }).join(' ');
    return html?'<span class="position-eligibility">'+html+(e.conversion?' <span class="eligibility-conversion" title="Fielding tools do not establish a playable bat">conversion</span>':'')+'</span>':'';
  }
  function matches(e,pos,mode){
    if(!e || !e.positions)return false;
    var allowed=mode==='ready'?['ready']:mode==='experience'?['experience']:mode==='training'?['training']:mode==='scouting'?['scouting']:mode==='longer_shot'?['longer_shot']:['ready','experience','training','borderline','scouting'];
    var candidates=pos==='OF'?['LF','CF','RF']:pos==='LF/RF'?['LF','RF']:[pos];
    return candidates.some(function(p){return e.positions[p] && allowed.indexOf(e.positions[p].state)>=0;});
  }
  return {badges:badges,matches:matches,escape:esc};
})();
