#!/usr/bin/env python3
"""Read-only PPL vs Retrosheet season-environment audit (GM years 1948–55).

Uses counting-stat rates, regular-season game logs and historical team IDs.
Never fits historical rates to current player membership or writes league.db.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import html
import io
import json
import math
from pathlib import Path
import re
import sqlite3
import statistics
import zipfile

ATTRIBUTION = ('The information used here was obtained free of charge from and is copyrighted by Retrosheet. '
               'Interested parties may contact Retrosheet at "www.retrosheet.org".')
METRICS = {
    'rpg': ('Runs / team-game', 1), 'hr_pa': ('HR / 100 PA', 100),
    'bb_pa': ('BB / 100 PA', 100), 'k_pa': ('K / 100 PA', 100),
    'bip_pa': ('Balls in play / 100 PA', 100), 'sb_pa': ('SB / 100 PA', 100),
    'sb_success': ('SB success %', 100), 'errors_g': ('Errors / team-game', 1),
    'avg': ('AVG', 1), 'obp': ('OBP', 1), 'slg': ('SLG', 1), 'era': ('ERA', 1),
}


def ratio(a, b):
    return a/b if b else None


def rates(t):
    pa, ab = t['pa'], t['ab']
    return {
        'rpg': ratio(t['r'],t['team_games']), 'hr_pa': ratio(t['hr'],pa),
        'bb_pa': ratio(t['bb'],pa), 'k_pa': ratio(t['k'],pa),
        'bip_pa': ratio(ab-t['k']-t['hr']+t['sf'],pa), 'sb_pa': ratio(t['sb'],pa),
        'sb_success': ratio(t['sb_cs_known'],t['sb_cs_known']+t['cs_known']) if t['cs_coverage']>=.95 else None,
        'errors_g': ratio(t['e'],t['team_games']) if t['error_coverage']>=.95 else None,
        'avg': ratio(t['h'],ab), 'obp': ratio(t['h']+t['bb']+t['hbp'],ab+t['bb']+t['hbp']+t['sf']),
        'slg': ratio(t['h']+t['d']+2*t['t']+3*t['hr'],ab),
        'era': ratio(27*t['er'],t['outs']),
    }


def historical(root):
    totals={}
    for path in sorted(Path(root).glob('gl*.zip')):
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                m=re.fullmatch(r'gl(\d{4})\.txt',Path(name).name,re.I)
                if not m or not 1948<=int(m[1])<=1970:
                    continue
                year=int(m[1])
                if year in totals:
                    raise ValueError(f'Duplicate game-log season: {year}')
                t=defaultdict(float);t['year']=year
                rows=csv.reader(io.StringIO(archive.read(name).decode('utf-8-sig')))
                for row in rows:
                    if len(row)<77 or row[4] not in ('AL','NL') or row[7] not in ('AL','NL'):
                        continue
                    t['team_games']+=2
                    t['r']+=int(row[9])+int(row[10])
                    t['outs']+=int(row[11]) if row[11] else 0
                    for offset in (0,28):
                        def number(index):
                            value=row[index+offset]
                            return int(value) if value else 0
                        for key,index in [('ab',21),('h',22),('d',23),('t',24),('hr',25),
                                          ('sh',27),('sf',28),('hbp',29),('bb',30),('ibb',31),
                                          ('k',32),('sb',33),('ci',36),('er',39),('e',45)]:
                            t[key]+=number(index)
                        if row[34+offset] and row[33+offset]:
                            t['cs_team_games']+=1;t['cs_known']+=number(34);t['sb_cs_known']+=number(33)
                        if row[45+offset]:t['error_team_games']+=1
                        if all(row[i+offset] for i in (21,22,25,29,30,32,33,45)):
                            t['core_team_games']+=1
                t['pa']=sum(t[k] for k in ['ab','bb','hbp','sf','sh','ci'])
                t['cs_coverage']=t['cs_team_games']/t['team_games']
                t['error_coverage']=t['error_team_games']/t['team_games']
                t['core_coverage']=t['core_team_games']/t['team_games']
                if t['core_coverage']<.99:
                    raise ValueError(f'Incomplete core data for {year}: {t["core_coverage"]:.1%}')
                totals[year]={'totals':dict(t),'rates':rates(t)}
    return totals


def ppl(conn, team_ids):
    results={};ph=','.join('?' for _ in team_ids)
    # Do NOT use mlb_* views: current league membership can exclude a player
    # who played in PPL historically and has since departed to another league.
    for year in range(1948,1956):
        params=[year]+list(team_ids)
        bat=conn.execute(f'SELECT '+','.join(f'SUM({k}) AS {k}' for k in
            ['pa','ab','h','d','t','hr','r','bb','k','sb','cs','hbp','sf','sh','ci'])+
            f' FROM batting_stats WHERE year=? AND split_id=1 AND league_id IS NULL AND team_id IN ({ph})',params).fetchone()
        t={k:bat[k] or 0 for k in bat.keys()}
        authoritative=conn.execute('SELECT '+','.join(f'SUM({k}) AS {k}' for k in
            ['pa','ab','h','hr','r','bb','k','sb'])+
            f' FROM team_batting_stats WHERE year=? AND split_id=1 AND team_id IN ({ph})',params).fetchone()
        coverage={k:ratio(t[k],authoritative[k]) for k in authoritative.keys()}
        for k in authoritative.keys():t[k]=authoritative[k] or 0
        pit=conn.execute(f'SELECT SUM(gs) AS games,SUM(outs) AS outs,SUM(er) AS er FROM pitching_stats '
            f'WHERE year=? AND split_id=1 AND league_id IS NULL AND team_id IN ({ph})',params).fetchone()
        fld=conn.execute(f'SELECT SUM(e) AS e,SUM(po) AS po FROM fielding_stats '
            f'WHERE year=? AND league_id IS NULL AND team_id IN ({ph})',params).fetchone()
        t.update(team_games=pit['games'],outs=pit['outs'],er=pit['er'],e=fld['e'],year=year)
        cs=conn.execute(f'SELECT SUM(CASE WHEN cs IS NOT NULL THEN pa ELSE 0 END)*1.0/NULLIF(SUM(pa),0) '
            f'FROM batting_stats WHERE year=? AND split_id=1 AND league_id IS NULL AND team_id IN ({ph})',params).fetchone()[0]
        t.update(cs_coverage=cs or 0,error_coverage=min(1,ratio(fld['po'],pit['outs']) or 0),
                 sb_cs_known=t['sb'],cs_known=t['cs'])
        results[year]={'totals':t,'rates':rates(t),'batting_coverage':coverage}
    return results


def correlation(xs,ys):
    if len(xs)<3:return None
    try:return statistics.correlation(xs,ys)
    except statistics.StatisticsError:return None


def compare(ppl_data,real_data):
    summary={}
    for metric in METRICS:
        years=[y for y in range(1948,1956) if ppl_data[y]['rates'][metric] is not None and real_data[y]['rates'][metric] is not None]
        xs=[real_data[y]['rates'][metric] for y in years];ys=[ppl_data[y]['rates'][metric] for y in years]
        ratios=[a/b for a,b in zip(ys,xs) if b]
        constant_errors=[];historical_errors=[];predictions=[]
        for i in range(3,len(years)):
            # Target-year MLB history is a known input to historical modifiers;
            # no target-year PPL outcome enters either training baseline.
            constant=statistics.mean(ys[:i])
            historical=statistics.mean(ys[j]/xs[j] for j in range(i))*xs[i]
            constant_errors.append((constant-ys[i])**2)
            historical_errors.append((historical-ys[i])**2)
            predictions.append({'year':years[i],'ppl':ys[i],'fixed':constant,'historical_scaled':historical})
        fixed_rmse=math.sqrt(statistics.mean(constant_errors)) if constant_errors else None
        hist_rmse=math.sqrt(statistics.mean(historical_errors)) if historical_errors else None
        sign_agreement=sum((xs[i]-xs[i-1])*(ys[i]-ys[i-1])>0 for i in range(1,len(xs)))
        summary[metric]={'n_seasons':len(years),'correlation':correlation(xs,ys),
            'mean_ppl_mlb_ratio':statistics.mean(ratios) if ratios else None,
            'mean_absolute_pct_difference':statistics.mean(abs(v-1) for v in ratios) if ratios else None,
            'same_direction_changes':sign_agreement,'change_pairs':max(0,len(years)-1),
            'fixed_rmse':fixed_rmse,'historical_rmse':hist_rmse,
            'historical_rmse_reduction':1-hist_rmse/fixed_rmse if fixed_rmse else None,
            'rolling_predictions':predictions}
    return summary


def render(report):
    def fmt(value,mult=1):return '—' if value is None else f'{value*mult:.3f}'
    parts=['<!doctype html><meta charset="utf-8"><title>PPL run-environment audit</title>',
      '<style>body{font:16px system-ui;max-width:1250px;margin:36px auto;padding:0 20px;color:#223}table{border-collapse:collapse;width:100%;font-size:13px;margin:18px 0}th,td{padding:9px;border-bottom:1px solid #ddd;text-align:right}th:first-child,td:first-child{text-align:left}th{background:#eef2f6}p{line-height:1.65}.note{background:#f1f4f8;padding:14px}h2{margin-top:30px}</style>',
      '<h1>PPL vs historical MLB, 1948–1955</h1>',
      '<p class="note">Only the GM-managed seasons are used to assess historical alignment. This tests observed environments, not the actual OOTP modifier settings. Talent, parks and manager strategy can also move league rates.</p>',
      '<p>Primary PPL counts use team totals, cross-checked against player totals. Team-games are reconstructed from pitcher starts because stored team games are zero. Rates use matched denominators, not raw league totals.</p>',
      '<h2>Eight-season alignment</h2><table><tr><th>Metric</th><th>Seasonal correlation</th><th>Mean absolute gap</th><th>Rolling RMSE reduction vs fixed baseline</th></tr>']
    for metric in ('rpg','hr_pa','bb_pa','k_pa','bip_pa','sb_success','errors_g'):
        s=report['comparison'][metric]
        parts.append('<tr><td>'+html.escape(METRICS[metric][0])+'</td><td>'+fmt(s['correlation'])+'</td><td>'+fmt(s['mean_absolute_pct_difference'],100)+'%</td><td>'+fmt(s['historical_rmse_reduction'],100)+'%</td></tr>')
    parts += ['</table><p>Positive RMSE reduction means the historical-shaped model predicted PPL better than the fixed baseline. Training uses only earlier PPL seasons; target-season MLB history is an external input already known to a historical simulation. Five rolling holdouts span 1951–1955.</p><h2>Year-by-year comparison</h2>']
    for metric in ['rpg','hr_pa','bb_pa','k_pa','bip_pa','sb_pa','sb_success','errors_g','avg','obp','slg','era']:
        label,mult=METRICS[metric];s=report['comparison'][metric]
        parts += [f'<h3>{html.escape(label)}</h3><table><tr><th>Season</th><th>PPL</th><th>MLB</th><th>PPL / MLB</th></tr>']
        for y in range(1948,1956):
            p=report['ppl'][y]['rates'][metric];r=report['historical'][y]['rates'][metric]
            parts.append(f'<tr><td>{y}</td><td>{fmt(p,mult)}</td><td>{fmt(r,mult)}</td><td>{fmt(ratio(p,r) if p is not None and r else None)}</td></tr>')
        parts.append('</table><p>Seasonal correlation: '+fmt(s['correlation'])+'; mean absolute gap: '+fmt(s['mean_absolute_pct_difference'],100)+'%. Historical-shaped model reduces rolling prediction RMSE versus a fixed PPL baseline by '+fmt(s['historical_rmse_reduction'],100)+'% (1951–55 holdouts).</p>')
    parts += ['<h2>Future environments: scenarios, not a PPL forecast</h2><table><tr><th>MLB season</th><th>Runs/G</th><th>HR/100 PA</th><th>BB/100 PA</th><th>K/100 PA</th><th>BIP/100 PA</th></tr>']
    for y in [1956,1960,1963,1965,1968,1970]:
        r=report['historical'][y]['rates'];parts.append('<tr><td>'+str(y)+'</td>'+''.join('<td>'+fmt(r[k],1 if k=='rpg' else 100)+'</td>' for k in ['rpg','hr_pa','bb_pa','k_pa','bip_pa'])+'</tr>')
    parts.append('</table>')
    backtest=report.get('weights_backtest')
    if backtest:
        models=backtest['models'];old=models['legacy_batting_index'];new=models['asof_four_tool_fit']
        improvement=1-new['rmse']/old['rmse']
        parts += ['<h2>Batting-weight validation</h2>',
          '<p>Preseason 1954 tools trained the model ('+str(backtest['train_n'])+' hitters). Preseason 1955 tools predicted 1955 outcomes ('+str(backtest['test_n'])+' hitters), with at least 200 PA. Ratings after April 1 of the relevant season are excluded.</p>',
          '<p>The four-tool fit reduced held-out wOBA prediction RMSE by '+f'{improvement:.1%}'+', from '+f'{old["rmse"]:.5f}'+' to '+f'{new["rmse"]:.5f}'+'. Correlation increased from '+f'{old["r"]:.3f}'+' to '+f'{new["r"]:.3f}'+'. This is one season of holdout evidence, not proof of globally optimal weights or a fifteen-year forecast.</p>',
          '<p>The applied consistency fix aligns visible current/potential batting indices with the existing active PPL run-space fit. Main composite, main potential, FV and surplus do not receive a future historical scenario adjustment.</p>']
    parts += ['<h2>Coverage and limitations</h2><ul>',
      '<li>1948–1953 OBP comparisons use unrecorded sacrifice flies as zero; sacrifice totals follow each source’s historical rules.</li>',
      '<li>CS success is suppressed where fewer than 95% of historical team-games have both SB and CS reported. PPL CS coverage is checked by plate appearances.</li>',
      '<li>Fielding error counts do not measure range, positioning, throwing value or catcher framing. No blanket defensive multiplier is justified by errors alone.</li>',
      '<li>This is an eight-season environment audit, not a validation of a player’s eventual prime or a fifteen-year prospect outcome model.</li>',
      '<li>Current player membership is not used to exclude historical PPL careers. The mlb_* views would otherwise omit players who subsequently changed leagues.</li>',
      '</ul><p>'+html.escape(ATTRIBUTION)+'</p><p><a href="https://www.retrosheet.org/gamelogs/index.html">Retrosheet game logs</a> · <a href="https://www.retrosheet.org/gamelogs/glfields.txt">Field definitions</a> · <a href="report.json">Full results and rolling predictions</a></p>']
    return ''.join(parts)


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--db',type=Path,required=True)
    ap.add_argument('--retrosheet-dir',type=Path,required=True);ap.add_argument('--out',type=Path,required=True)
    args=ap.parse_args();settings=json.loads((args.db.parent/'config'/'league_settings.json').read_text())
    ids=sorted(int(x) for x in settings['team_names'])
    conn=sqlite3.connect(args.db.resolve().as_uri()+'?mode=ro',uri=True);conn.row_factory=sqlite3.Row
    p=ppl(conn,ids);real=historical(args.retrosheet_dir)
    report={'managed_years':[1948,1955],'ppl':p,'historical':real,'comparison':compare(p,real),
            'sources':json.loads((args.retrosheet_dir/'sources.json').read_text()),'attribution':ATTRIBUTION}
    backtest=args.out/'weights_backtest.json'
    if backtest.exists():
        report['weights_backtest']=json.loads(backtest.read_text())
    args.out.mkdir(parents=True,exist_ok=True);(args.out/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    (args.out/'report.html').write_text(render(report))
    for k in ['rpg','hr_pa','bb_pa','k_pa','bip_pa','sb_success','errors_g']:
        s=report['comparison'][k]
        print(k,json.dumps({x:round(s[x],4) if isinstance(s[x],float) else s[x] for x in ['correlation','mean_ppl_mlb_ratio','mean_absolute_pct_difference','historical_rmse_reduction','n_seasons']}))


if __name__=='__main__':main()
