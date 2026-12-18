"""Run-environment consistency helpers, independent of database writes."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import math
from pathlib import Path

BATTING_KEYS = ('contact', 'gap', 'power', 'eye')


@dataclass(frozen=True)
class RatingContext:
    """The same league calibration for batch, split and upload evaluations.

    Split composites remain tools-only; overall composites may additionally
    blend observed MLB results in the batch pipeline. No future-era bonus.
    """
    weights: dict
    positional_models: dict
    enabled: bool = False

    @property
    def transforms(self):
        return self.weights.get('tool_transforms') or {}

    def hitter_kwargs(self, bucket, *, age=None, level=None):
        if not self.enabled:
            return {}
        from statsplusplus.data.evaluation_engine import PROSPECT_NEUTRAL_POS_MAX_AGE
        return {'run_space': self.weights.get('run_space'),
                'bucket': 'COF' if bucket in ('LF','RF','OF') else bucket,
                'positional_models': self.positional_models,
                'neutral_position': (level is not None and str(level) != '1' and
                                     age is not None and age <= PROSPECT_NEUTRAL_POS_MAX_AGE)}


def load_rating_context(league_dir, weights=None):
    """PPL adoption only; other leagues keep their established calculations."""
    from statsplusplus.data.evaluation_engine import load_tool_weights
    from statsplusplus.utils.positions import load_positional_models
    league_dir = Path(league_dir)
    enabled = league_dir.name.lower() == 'ppl'
    return RatingContext(weights if weights is not None else load_tool_weights(league_dir),
                         load_positional_models(league_dir) if enabled else {}, enabled)


def align_batting_weights(weights):
    """Align descriptive batting indices with the active tool→wOBA model.

    Changes the four batting shares only. Existing offense/defense/running
    totals, pitching weights, transforms and run-space coefficients survive.
    A missing, negative or nonfinite fit leaves the legacy profile intact.
    """
    result=deepcopy(weights)
    fit=(weights.get('run_space') or {}).get('tool_woba_fit')
    if not isinstance(fit,(list,tuple)) or len(fit)!=5:
        return result
    if not all(isinstance(v,(int,float)) and math.isfinite(v) for v in fit):
        return result
    coefficients=fit[1:]
    if any(v<0 for v in coefficients) or sum(v>0 for v in coefficients)<2:
        return result
    total=sum(coefficients)
    shares={key:value/total for key,value in zip(BATTING_KEYS,coefficients)}
    for profile in result.get('hitter',{}).values():
        batting_total=sum(profile.get(key,0) for key in BATTING_KEYS)
        if batting_total>0:
            for key in BATTING_KEYS:
                profile[key]=round(batting_total*shares[key],8)
    result['batting_index_source']='active_run_space_tool_woba_fit'
    result['batting_index_shares']=shares
    return result


def prime_environment_context(age, current_year, historical, peak_age=26):
    """A conditional historical climate, never a future talent prediction.

    Prime is the model's hitter peak age through four seasons later. Ages
    already beyond that peak have no prospect-prime context. Missing years
    remain missing; no substitution of 1968 for the entire 1960s.
    """
    if age is None or not 14<=age<peak_age:
        return None
    first=current_year+peak_age-age
    years=list(range(first,first+5))
    available=[historical.get(str(y)) for y in years if historical.get(str(y))]
    baseline=historical.get(str(current_year))
    if not available or not baseline:
        return None
    means={key:sum(row[key] for row in available)/len(available)
           for key in ('rpg','hr_pa','bb_pa','k_pa','bip_pa')}
    return {'first_year':first,'last_year':first+4,'peak_ages':[peak_age,peak_age+4],
            'covered_seasons':len(available),'requested_seasons':5,'means':means,
            'indices':{key:means[key]/baseline[key] for key in means if baseline[key]},
            'scenario':'historical MLB; conditional, not confirmed PPL modifiers'}
