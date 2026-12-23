"""Join separately sealed V14 panel and delay evidence without replacing any observations."""
import argparse
from collections import Counter
from math import fsum
from pathlib import Path

from tools.data.build_jakarta_v2 import rows as read_rows
from . import run_v14 as run, v14_pressure as pressure
from .gap_panel import read, require, sha, source


def verified(root, name):
    path = root/'audit'/name
    require(sha(path) == read(root/'evidence/files.json')['audit/'+name], path)
    return read_rows(path)


def decision(panel, load):
    plan = run.settings()
    for root, cfg in ((panel, plan), (load, pressure.settings())):
        index = read(root/'evidence/files.json')
        require(read(root/'plan.json') == cfg and sha(root/'plan.json') == index['plan.json'], root)
        for name, code in read(root/'evidence/modules.json').items():
            require(code == source(name), name)
    for root, name in ((panel, 'stability.json'), (load, 'summary.json')):
        require(sha(root/'audit'/name) == read(root/'evidence/files.json')['audit/'+name], name)
    full, extra = read(panel/'audit/stability.json'), read(load/'audit/summary.json')
    require(full['runs'] == 7560 and extra['runs'] == 136 and list(full['gates']) == plan['gates'] and
            list(full['panel_checks']) == plan['freeze'][:-1] and extra['criterion'] == plan['freeze'][-1],
            'Coverage or gate drift')
    checks = dict(full['panel_checks'])
    checks[extra['criterion']] = extra['passed']
    require(all(full['gates'].values()) == full['accepted'] == checks[plan['freeze'][0]], 'Inconsistent gate')
    base = {(r['arm'], r['key']): r for r in verified(panel, 'runs.csv')}
    repeat = verified(load, 'runs.csv')
    require(len(base) == 7560 and len(repeat) == 136, 'Missing raw summaries')
    different = [r for r in repeat if any(r[f] != base[r['arm'], r['key']][f] for f in pressure.FIELDS)]
    checks[extra['criterion']] = extra['passed'] and not different
    data = verified(panel, 'comparisons.csv')
    excluded = {r['key'].rsplit('_', 1)[0] for r in verified(panel, 'flagged.csv')}
    results = []
    for a in plan['arms']:
        rows = [r for r in data if r['arm'] == a and r['benchmark'] == 'sequential']
        require(len(rows) == 1260, a)
        for label, selection in [('all', rows), ('complete_both', [r for r in rows
                                                   if r['key'].removesuffix('_joint') not in excluded])]:
            saving = fsum(float(t['saving']) for t in selection)
            control = fsum(float(t['control']) for t in selection)
            results.append(dict(arm=a, group=label, n=len(selection), outcome=dict(Counter(r['result'] for r in selection)),
                                saving=saving, percent=100*saving/control if control else None))
    return dict(checks=checks, passed=all(checks.values()), results=results,
                differences_from_panel=[(r['arm'], r['key'], r['mode']) for r in different])


if __name__ == '__main__':
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('load', type=Path)
    args = parser.parse_args()
    print(json.dumps(decision(args.panel, args.load), indent=2))
