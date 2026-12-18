"""Manual scouting-request checklist; no game or valuation writes."""
from flask import Blueprint, render_template, request, abort
from scouting_target_queries import get_scouting_targets
from web_league_context import get_cfg

scouting_targets_bp = Blueprint('scouting_targets', __name__)


@scouting_targets_bp.get('/scouting-targets')
def scouting_targets():
    data = get_scouting_targets()
    selected = request.args.get('team', '')
    if selected and selected not in {str(org['tid']) for org in data['organizations']}:
        abort(400, description='Choose an organization in this league.')
    cfg = get_cfg()
    return render_template('scouting_targets.html', data=data, selected_team=selected,
                           league_key=cfg.league_dir.name)
