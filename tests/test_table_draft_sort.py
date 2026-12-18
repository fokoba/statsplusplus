"""Draft-history sorting must keep draft classes together in both directions."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize('direction,expected', [
    (1, ['old_early', 'old_late', 'old_unknown', 'new_early', 'new_late', 'undrafted']),
    (-1, ['new_late', 'new_early', 'old_late', 'old_early', 'old_unknown', 'undrafted']),
])
def test_draft_sort_uses_year_then_numeric_overall_and_keeps_missing_last(direction, expected):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for browser sorting tests')
    source = Path(__file__).parents[1] / 'web/static/sort.js'
    script = r'''
const fs = require('fs'), vm = require('vm');
const context = {document: {addEventListener() {}}};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
const rows = [
  ['new_early', '1955', '2'], ['old_late', '1954', '100'],
  ['undrafted', '', ''], ['old_early', '1954', '9'],
  ['new_late', '1955', '10'], ['old_unknown', '1954', ''],
].map(([id, draftYear, draftOverall]) => ({id, dataset: {draftYear, draftOverall}}));
rows.sort((a,b) => context.compareDraftCells(a,b,Number(process.argv[2])));
process.stdout.write(JSON.stringify(rows.map(r=>r.id)));
'''
    result = subprocess.run([node, '-e', script, str(source), str(direction)],
                            check=True, capture_output=True, text=True)
    assert json.loads(result.stdout) == expected
