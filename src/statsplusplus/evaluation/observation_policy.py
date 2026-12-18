"""PPL ratings-first observation policy: bounded, sample-aware corrections.

The batting cap has supporting 1955 holdout evidence. Other caps are cautious
policy safeguards, not independently backtested optimum weights.
"""
from __future__ import annotations

import math


def observation_weight(kind, sample):
    """No majority takeover, and no step to a full-season weight at a gate."""
    full, minimum, cap = {
        'bat': (700.,50.,.25), 'baserunning': (1200.,100.,.15),
        'fielding': (2700.,300.,.15), 'SP': (300.,15.,.25), 'RP': (150.,15.,.15),
    }[kind]
    if sample is None or not math.isfinite(sample) or sample < minimum:
        return 0.
    return cap * min(1.,(sample/full)**1.2)


def bound_observed_composite(base, candidate, sample, role='hitter'):
    """A secondary guard against noisy outliers: maximum +/-4, or +/-3 RP.

    The bound ramps with exposure too: a 50-PA or 15-IP reading cannot create
    a multi-point change, even if an upstream statistic is pathological.
    """
    full, cap = (150.,3.) if role=='RP' else (300.,4.) if role=='SP' else (700.,4.)
    if sample is None or not math.isfinite(sample) or sample<=0:
        return int(base)
    delta_cap=cap*min(1.,sample/full)
    delta=max(-delta_cap,min(delta_cap,candidate-base))
    return max(20,min(80,round(base+delta)))


def recent_hitter_facets(conn, pid, run_space, bucket, as_of_year):
    """Combine stints by season, weight rates by exposure and recency.

    Overall stats only: a platoon role must not silently turn its strong-side
    production into the observed estimate of an all-sides skill rating.
    No per-player 'latest season' loophole for a long-inactive player.
    """
    from statsplusplus.evaluation.woba import player_woba
    fields='pa,ab,h,d,t,hr,bb,ibb,hbp,sf,ubr'.split(',')
    rows=conn.execute('SELECT year,'+','.join('SUM('+k+') '+k for k in fields)+
        ' FROM mlb_batting_stats WHERE player_id=? AND split_id=1 AND year BETWEEN ? AND ? '
        'GROUP BY year ORDER BY year DESC',(pid,as_of_year-3,as_of_year)).fetchall()
    bat_total=bat_n=br_total=br_n=0.
    ww=run_space.get('woba_weights')
    if not ww:
        return None
    for row in rows:
        r=dict(row);pa=r.get('pa') or 0;recency=.7**(as_of_year-r['year'])
        if pa<=0:
            continue
        wo=player_woba(r,ww)
        if wo is not None:
            runs=(wo-run_space.get('lg_woba',.32))/run_space.get('woba_scale',1.28)*600
            bat_total+=runs*pa*recency;bat_n+=pa*recency
        if r.get('ubr') is not None:
            br_total+=r['ubr']*600*recency;br_n+=pa*recency
    codes={'C':(2,),'1B':(3,),'2B':(4,),'3B':(5,),'SS':(6,),'COF':(7,9),'CF':(8,)}.get(bucket,())
    fld_total=fld_n=0.
    if codes:
        rows=conn.execute('SELECT year,SUM(zr) zr,SUM(ip) ip FROM fielding_stats '
            'WHERE player_id=? AND league_id IS NULL AND year BETWEEN ? AND ? AND zr IS NOT NULL '
            'AND position IN ('+','.join('?' for _ in codes)+') GROUP BY year',
            (pid,as_of_year-3,as_of_year,*codes)).fetchall()
        for r in rows:
            ip=r['ip'] or 0;recency=.7**(as_of_year-r['year'])
            if ip>0:
                fld_total+=r['zr']*1350*recency;fld_n+=ip*recency
    if not any((bat_n,br_n,fld_n)):
        return None
    return {'bat_runs':bat_total/bat_n if bat_n else None,'bat_pa':bat_n,
            'br_runs':br_total/br_n if br_n else None,'br_pa':br_n,
            'fld_runs':fld_total/fld_n if fld_n else None,'fld_ip':fld_n,
            'ratings_first':True}


def pitcher_league_baselines(conn,as_of_year):
    """One league aggregation per batch, rather than per player-season."""
    rows=conn.execute('SELECT year,SUM(outs) outs,SUM(er) er,SUM(k) k,SUM(bb) bb,SUM(hra) hra,SUM(hp) hp '
        'FROM mlb_pitching_stats WHERE year BETWEEN ? AND ? AND split_id=1 GROUP BY year',
        (as_of_year-3,as_of_year)).fetchall()
    result={}
    for r in rows:
        ip=(r['outs'] or 0)/3.
        if ip>0:
            era=(r['er'] or 0)*9/ip
            constant=era-(13*(r['hra'] or 0)+3*((r['bb'] or 0)+(r['hp'] or 0))-2*(r['k'] or 0))/ip
            result[r['year']]=(era,constant)
    return result


def recent_pitcher_signal(conn,pid,as_of_year,lg_era,league_baselines=None):
    """FIP-based observed grade, with exposure and recency, rather than ERA.

    Year-specific league FIP constants remove league ERA/FIP offsets. Small
    samples still enter only through the bounded observation-weight ramp.
    """
    from statsplusplus.evaluation.composite import pitcher_stat_to_2080
    if league_baselines is None:
        league_baselines=pitcher_league_baselines(conn,as_of_year)
    rows=conn.execute('SELECT year,SUM(ip) ip,SUM(outs) outs,SUM(k) k,SUM(bb) bb,'
        'SUM(hra) hra,SUM(hp) hp FROM mlb_pitching_stats '
        'WHERE player_id=? AND split_id=1 AND year BETWEEN ? AND ? GROUP BY year',
        (pid,as_of_year-3,as_of_year)).fetchall()
    total=sample=0.
    for r in rows:
        ip=(r['outs']/3.) if r['outs'] else (r['ip'] or 0)
        if ip<=0:
            continue
        if r['year'] not in league_baselines:
            continue
        year_era,constant=league_baselines[r['year']]
        fip=(13*(r['hra'] or 0)+3*((r['bb'] or 0)+(r['hp'] or 0))-2*(r['k'] or 0))/ip+constant
        baseline=year_era if year_era>0 else lg_era
        if baseline<=0:
            continue
        grade=pitcher_stat_to_2080(200-100*fip/baseline)
        exposure=ip*.7**(as_of_year-r['year'])
        total+=grade*exposure;sample+=exposure
    return (total/sample,sample) if sample else (None,0.)
