"""Small, source-labeled historical scenarios for draft-prime context."""
from functools import lru_cache
import json

from statsplusplus.evaluation.run_environment import prime_environment_context
from web_league_context import get_cfg


@lru_cache(maxsize=4)
def _load(path, mtime):
    return json.loads(path.read_text())


def environment_context():
    cfg=get_cfg()
    path=cfg.league_dir/'config'/'run_environment_context.json'
    if cfg.league_dir.name.lower()!='ppl' or not path.exists():
        return None
    return _load(path,path.stat().st_mtime_ns)


def draft_prime_context(age):
    cfg=get_cfg();context=environment_context()
    if not context:
        return None
    return prime_environment_context(age,cfg.year,context['historical'],context.get('peak_age_hitter',26))
