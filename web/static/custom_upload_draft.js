/* Draft status is an ID-only overlay; uploaded scouting values stay untouched. */
(function () {
  'use strict';
  var controls = document.querySelector('.cu-draft-tools');
  if (!controls) return;
  var mode = document.getElementById('cu-drafted-filter');
  var status = document.getElementById('cu-draft-status');
  var refresh = document.getElementById('cu-refresh-draft');
  var storageKey = 'statspp_custom_draft_mode_' + controls.dataset.draftScope;
  var busy = false;
  var hasSnapshot = false;
  try {
    var saved = localStorage.getItem(storageKey);
    if (['dim', 'hide', 'show'].includes(saved)) mode.value = saved;
  } catch (e) { /* Private storage must not block the uploaded results. */ }

  window.cuDraftModeChanged = function () {
    try { localStorage.setItem(storageKey, mode.value); } catch (e) { /* Optional. */ }
    cuFilterResults();
  };

  window.cuRefreshDraftPicks = async function () {
    if (busy) return;
    busy = true;
    if (typeof window.cuRefreshOsaRanks === 'function') window.cuRefreshOsaRanks();
    refresh.disabled = true;
    status.textContent = 'Checking draft picks…';
    var abort = new AbortController();
    var timeout = setTimeout(function () { abort.abort(); }, 20000);
    try {
      var response = await fetch('/api/draft-picks', {cache: 'no-store', signal: abort.signal});
      if (!response.ok) throw new Error('Draft status unavailable');
      var data = await response.json();
      if (data.error || !Array.isArray(data.picks)) throw new Error('Draft status unavailable');
      var picks = new Map(data.picks.filter(function (p) { return p.pid != null; })
        .map(function (p) { return [String(p.pid), p]; }));
      window.cuDraftPicksById = picks;
      var matched = 0;
      document.querySelectorAll('#custom-upload-table .cu-row').forEach(function (row) {
        var pick = picks.get(row.dataset.pid);
        var badge = row.querySelector('.cu-draft-badge');
        var draftedBy = row.querySelector('.drafted-by');
        if (draftedBy) draftedBy.textContent = draftedByText(pick);
        row.dataset.drafted = pick ? 'yes' : 'no';
        badge.hidden = !pick;
        if (pick) {
          matched++;
          badge.textContent = 'Drafted' + (pick.overall ? ' #' + pick.overall : '');
          badge.title = [pick.team, pick.round ? 'Round ' + pick.round : '',
            pick.pick ? 'Pick ' + pick.pick : ''].filter(Boolean).join(' · ');
        } else {
          badge.textContent = '';
          badge.removeAttribute('title');
        }
      });
      hasSnapshot = true;
      status.textContent = matched + ' drafted in this upload · checked ' +
        new Date().toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
      cuFilterResults();
    } catch (e) {
      status.textContent = hasSnapshot ? 'Could not refresh; showing the last successful draft check.' :
        'Draft status unavailable. Uploaded ratings are still available; retry to check picks.';
    } finally {
      clearTimeout(timeout);
      refresh.disabled = false;
      busy = false;
    }
  };
  cuFilterResults();
  cuRefreshDraftPicks();
  setInterval(function () {
    if (!document.hidden) cuRefreshDraftPicks();
  }, 60000);
})();
