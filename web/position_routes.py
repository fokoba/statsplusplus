"""Read-only position discovery routes."""
from flask import Blueprint, jsonify, render_template, request
from position_queries import find_position_candidates, eligibility_for_players
from web_league_context import get_cfg

position_bp = Blueprint('positions', __name__)


@position_bp.get('/position-finder')
def position_finder():
    cfg = get_cfg()
    teams = sorted(((tid, cfg.team_names_map.get(tid, str(tid))) for tid in cfg.mlb_team_ids), key=lambda t:t[1])
    return render_template('position_finder.html', teams=teams, my_team_id=cfg.my_team_id,
                           enabled=cfg.league_dir.name.lower() == 'ppl')


@position_bp.get('/api/position-finder')
def position_finder_data():
    try:
        tid = int(request.args['team']) if request.args.get('team') else None
        limit = max(1, min(300, int(request.args.get('limit', '200'))))
        data = find_position_candidates(position=request.args.get('position', 'CF'),
            mode=request.args.get('mode','all'), team_id=tid,
            kind=request.args.get('kind','all'), search=request.args.get('search','').strip()[:120], limit=limit,
            include_older=request.args.get('include_older','').lower() in ('1','true','on'))
        return jsonify(data)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400


@position_bp.get('/api/position-eligibility')
def position_eligibility_data():
    try:
        ids = [int(v) for v in request.args.get('ids','').split(',') if v]
        if len(ids)>300 or any(pid<1 for pid in ids):
            raise ValueError('Request up to 300 valid player IDs.')
        return jsonify({'players': eligibility_for_players(ids)})
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
