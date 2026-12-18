/* The draft's defensive-path rules, applied to an entire organization's roster. */
var MinorDefensivePaths = (function () {
  'use strict';
  var cachedPlayers = new WeakMap();
  var columnPosition = null;
  var controls = document.getElementById('minor-path-controls');

  function player(row) {
    if (!cachedPlayers.has(row)) {
      cachedPlayers.set(row, {defensive_paths: JSON.parse(row.dataset.defensivePaths || '{}')});
    }
    return cachedPlayers.get(row);
  }

  function selection() {
    var position = document.getElementById('pos-filter').value;
    return isDefensivePathPosition(position) && document.getElementById('eligibility-mode').value !== 'listed' ? position : null;
  }

  function select(position) {
    document.getElementById('pos-filter').value = position;
    document.getElementById('eligibility-mode').value = 'all';
    applyFilters();
  }

  function matches(row, position, mode) {
    var p = player(row);
    var path = defensivePath(p, position);
    if (!isDefensiveCandidate(p, position, DEFENSIVE_LONG_SHOTS || mode === 'longer_shot')) return false;
    if (mode === 'longer_shot') return !!path.speculative;
    return mode === 'all' || PositionEligibility.matches(JSON.parse(row.dataset.eligibility || 'null'), position, mode);
  }

  function insertColumns(anchor, html) {
    var range = document.createRange();
    range.selectNode(anchor);
    var fragment = range.createContextualFragment(html);
    Array.from(fragment.children).forEach(function (cell) { cell.classList.add('minor-path-column'); });
    anchor.after(fragment);
  }

  function sync() {
    var position = selection();
    DEFENSIVE_LONG_SHOTS = document.getElementById('minor-path-long-shots').checked;
    DEFENSIVE_INCLUDE_OLDER = document.getElementById('minor-path-older').checked;
    controls.querySelectorAll('button[data-path]').forEach(function (button) {
      var active = button.dataset.path === (position || 'all');
      button.classList.toggle('active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    document.getElementById('minor-roster-tabs').hidden = !!position;
    document.querySelectorAll('.minor-general-fit').forEach(function (cell) { cell.hidden = !!position; });
    document.getElementById('minor-path-pitcher-csv').hidden = !position;
    var csv = document.querySelector('.csv-btn');
    csv.textContent = position ? 'Hitters CSV' : '⬇ CSV';
    var exportTab = position ? 'hitters' : currentTab;
    csv.setAttribute('onclick', csv.getAttribute('onclick')
      .replace(/org-(hitters|pitchers)-table/g, 'org-' + exportTab + '-table')
      .replace(/_milb_(hitters|pitchers)/g, '_milb_' + exportTab));
    var summary = document.getElementById('minor-path-summary');
    summary.hidden = !position;
    if (position) {
      var target = position === 'C' ? '70 C / 65 blocking / 70 framing / 65 arm' :
        position === 'SS' ? '70 SS / 70 infield range' : '65+ CF / 70 outfield range (70/70 ideal)';
      summary.textContent = 'Target: ' + target + '. Shows hitters and pitcher conversions together, including unreported position grades. ' +
        'Age 24 is a youth-focus guide, not a training cutoff. Fit is a scouting guide, not a success probability; FV and surplus retain the player’s valuation role.';
    }
    document.querySelectorAll('.minor-path-caption').forEach(function (caption) { caption.hidden = !position; });
    if (position !== columnPosition) {
      document.querySelectorAll('.minor-path-column').forEach(function (cell) { cell.remove(); });
      document.querySelectorAll('.roster-tab-table').forEach(function (table) {
        if (position) {
          insertColumns(table.tHead.rows[0].cells[3], pathHeader(position));
          Array.from(table.tBodies[0].rows).forEach(function (row) {
            insertColumns(row.cells[3], pathCells(player(row), position));
          });
        }
        if (typeof initSort === 'function') initSort(table);
      });
      columnPosition = position;
    }
    return position;
  }
  return {select: select, matches: matches, sync: sync};
})();
