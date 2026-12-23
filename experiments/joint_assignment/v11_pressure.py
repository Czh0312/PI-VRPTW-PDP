"""Reproduce preemption during initial construction in a separate controlled trial."""
import argparse
from collections import Counter
import os
from pathlib import Path
from threading import active_count
from time import perf_counter, sleep
from unittest.mock import patch

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import run_v11, stable_seed, v11_search
from .audit_gap import csv
from .audit_routes import measure
from .audit_stable_freight import seal
from .gap_panel import caps, problem, read, require, route, sha, source
from .panel_acceptance import isolated
from .recovery_seed import SEED_TIME
from .stable_seed import identity, signature
from .v11_supply import REFERENCE

PAUSE = .70


def settings():
    cfg = run_v11.settings()
    path = 'audit/flagged.csv'
    require(sha(REFERENCE/path) == read(REFERENCE/'evidence/files.json')[path], path)
    issues = {r['key'] for r in rows(REFERENCE/path) if r['cutoff'] == '1'}
    jobs = [j for j in cfg['tasks'] if j['key'] in issues]
    require(len(jobs) == len(issues) == 7 and SEED_TIME == .64, 'Expected seven prior construction cuts')
    return dict(cfg, tasks=jobs, pause=PAUSE, old=SEED_TIME, stress=source('v11_pressure'), workers=1)


def timed(p, old, delay):
    # Real elapsed time, including the pause, remains chargeable. The hook
    # only blocks the first build in this single-threaded diagnostic process.
    require(active_count() == 1, 'Run stress checks in isolation')
    build = stable_seed.build
    waits = []

    def interrupted(*args):
        if not waits:
            tick = perf_counter()
            if delay:
                sleep(delay)
            waits.append(perf_counter()-tick)
        return build(*args)

    with isolated(), patch.object(stable_seed, 'build', interrupted):
        if old:
            work, log = Counter(), {}
            start = perf_counter()
            stable_seed.construct(p, None, start+SEED_TIME, work, v11_search.LIMIT, log)
            result = dict(cutoff=bool(log['timeout']), wall=perf_counter()-start, seed=log)
        else:
            result = v11_search.schedule(p)
    require(len(waits) == 1 and waits[0] >= delay, 'Failed to inject a single pause')
    return dict(wait=waits[0], load=os.getloadavg()[0], **result)


def run(root):
    cfg = settings()
    root.mkdir(parents=True, exist_ok=False)
    caps.save(root/'plan.json', cfg)
    for mode in ('legacy', 'normal', 'paused'):
        (root/mode/'routes').mkdir(parents=True)
    for index, j in enumerate(cfg['tasks']):
        p = problem(j).with_options(pool_max=j['cap'], free_assignment=True)
        modes = ['normal', 'legacy', 'paused']
        for mode in (modes if index % 2 == 0 else modes[::-1]):
            rec = timed(p, mode == 'legacy', 0. if mode == 'normal' else cfg['pause'])
            caps.save(route(root, mode, j), dict(job=j, mode=mode, **rec))
        print(j['key'], flush=True)


def replay(root, check=False):
    cfg = settings()
    require(read(root/'plan.json') == cfg and len(list(root.glob('*/routes/*.json'))) == 21, 'Stress protocol')
    data = []
    for j in cfg['tasks']:
        k = j['key']
        p = problem(j).with_options(pool_max=j['cap'], free_assignment=True)
        row = dict(key=k)
        for mode in ('legacy', 'normal', 'paused'):
            rec = read(route(root, mode, j))
            require(rec['job'] == j and rec['mode'] == mode and
                    rec['wall'] >= rec['wait'] >= (0. if mode == 'normal' else cfg['pause']), k)
            seed = rec['seed'] if mode == 'legacy' else rec['prefix']['seed']
            fields = dict(wall=rec['wall'], load=rec['load'], wait=rec['wait'], cutoff=int(rec['cutoff']),
                          attempts=sum(seed['attempts']), planned=sum(seed['planned']), timeout=seed['timeout'])
            if mode != 'legacy':
                r = rec['result']
                measure(p, seed['initial'], j, True)
                v = measure(p, r, j)
                require(identity(r, p) == rec['final_id'] and seed['seconds'] >= rec['wait'], k)
                fields.update(initial=identity(seed['initial'], p), final=rec['final_id'], seed_seconds=seed['seconds'],
                              work=signature(r['info']['dispatch']), cost=v['objective'], seed_cutoff=int(seed['cutoff']))
            row.update({mode+'_'+name: v for name, v in fields.items()})
        for key in ('initial', 'work', 'final', 'cost'):
            row['same_'+key] = int(row['normal_'+key] == row['paused_'+key])
        data.append(row)
    stats = {k: sum(r[k] for r in data) for k in ('legacy_cutoff', 'normal_cutoff', 'paused_cutoff',
             'paused_seed_cutoff', 'same_initial', 'same_work', 'same_final', 'same_cost')}
    stats.update(n=len(data), maximum=max(t['paused_wall'] for t in data),
                 late=sum(t['paused_wall'] > cfg['seconds'] for t in data),
                 completed=sum(t['paused_attempts'] == t['paused_planned'] == 32 for t in data))
    seal(root, {'stress.csv': csv(data), 'summary.json': json_bytes(stats)}, ('v11_pressure', 'audit_routes'), check)
    print(stats, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not args.check:
        run(args.root)
    replay(args.root, args.check)
