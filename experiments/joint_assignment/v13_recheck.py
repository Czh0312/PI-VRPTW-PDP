"""Fresh three-lane checks at every cap for cases flagged in either full V13 panel."""
import argparse
from collections import defaultdict
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_v13 as audit, run_v12 as protocol, v13_reclaim as solver
from .audit_gap import csv
from .audit_stable_freight import seal
from .gap_panel import ARCHIVE, problem, read, require, sha, source

PANELS = ('m6_v13_fair_20261219', 'm6_v13_reclaim_20261219')


def inputs():
    references, flagged, history = [], set(), {}
    for name in PANELS:
        root = ARCHIVE.parent/name
        manifest = root/'evidence/files.json'
        hashes = read(manifest)
        for key in ('audit/flagged.csv', 'audit/runs.csv'):
            require(hashes[key] == sha(root/key), key)
        history[name] = sha(manifest)
        flagged.update((r['case'], r['scenario']) for r in rows(root/'audit/flagged.csv'))
        references.append({(r['arm'], r['key']): r for r in rows(root/'audit/runs.csv')})
    cfg = solver.settings()
    jobs = [j for j in cfg['tasks'] if (j['case'], j['scenario']) in flagged]
    require(len(jobs) == 4*len(flagged) > 0, 'Missing cap')
    return dict(cfg, tasks=jobs, panels=history, recheck=source('v13_recheck')), references


def replay(root, check=False):
    cfg, refs = inputs()
    n = len(cfg['tasks'])
    require(read(root/'plan.json') == cfg and len(list(root.glob('*/routes/*.json'))) == 6*n and
            len(list((root/'dispatch').glob('*.json'))) == 2*n, root)
    records, batches, paid, ids = [], [], [], {}
    by_case = defaultdict(set)
    slow = False
    for i, (arm, jobs) in enumerate(protocol.tasks(cfg)):
        actual, wave, slow = audit.last.dispatch(root, i, arm, jobs, slow)
        batches.append(wave)
        for j, raw in zip(jobs, actual, strict=True):
            key = j['key']
            row, first, _, _ = audit.examine(problem(j), j, arm, raw, cfg)
            if first:
                paid.append(first)
                by_case[j['case'], j['scenario']].add((first['home'], first['final_id'], first['work_id']))
            for label, ref in zip(('original', 'reclaim'), refs, strict=True):
                old = ref[arm, key]
                row[label+'_final'] = int(row['final_id'] == old['final_id'])
                row[label+'_saved'] = float(old['cost'])-row['cost']
                row[label+'_steps'] = row['iterations']-int(old['iterations'])
            ids[arm, key] = row
            records.append(row)
    pairs = [(r, ids['reverse', key]) for (a, key), r in ids.items() if a == 'forward']
    require(len(ids) == 6*n and len(pairs) == 3*n and len(paid) == 2*n and
            all(x['lane'] != y['lane'] for x, y in pairs), root)
    stats = dict(runs=len(records), pairs=len(pairs), freight_inputs=len(by_case),
                 freight_different=sum(len(v) > 1 for v in by_case.values()),
                 freight_late=sum(t['late'] for t in paid), freight_excess=sum(t['excess'] for t in paid),
                 max_time=max(r['wall'] for r in records), max_skew=max(t['spread'] for t in batches),
                 min_overlap=min(t['overlap'] for t in batches), high=sum(t['high'] for t in batches),
                 **{k: sum(r[k] for r in records) for k in ('initial', 'feasible', 'cutoff', 'late', 'excess',
                                                            'protected', 'original_final', 'reclaim_final')},
                 **{'same_'+k: sum(x[k] == y[k] for x, y in pairs)
                    for k in ('start_id', 'final_id', 'first_id', 'work_id', 'candidates_id')})
    seal(root, {'runs.csv': csv(records), 'batches.csv': csv(batches), 'freight.csv': csv(paid),
                'summary.json': json_bytes(stats)}, ('v13_recheck', *audit.MODULES), check)
    print(stats)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not args.check:
        plan, _ = inputs()
        with solver.search.bindings((solver.run_v13, 'task', solver.task)):
            solver.run_v13.run(args.root, plan)
    replay(args.root, args.check)
