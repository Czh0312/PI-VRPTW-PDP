"""Sensitivity check: give the archived locked scheduler the same V11 final neighbourhood."""
import argparse
from collections import Counter
from pathlib import Path
from time import perf_counter

from models.common.no_batch.audit import audit_solution
from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_panel_acceptance as panel, run_v11, v11_pairs, v11_search
from .audit_gap import csv
from .audit_routes import measure
from .audit_stable_freight import seal, timings
from .common import EPS
from .gap_panel import caps, problem, read, require, route, sha, source
from .gap_search import Planner
from .panel_acceptance import isolated
from .stable_seed import identity, signature
from .v11_supply import REFERENCE

JOINT = REFERENCE.parent/'m6_joint_v11_acceptance_20261218'


def settings():
    cfg = run_v11.settings()
    require(cfg == read(JOINT/'plan.json'), 'V11 trial drift')
    return dict(cfg, workers=1, control=source('v11_control'))


def inputs(j, arm, index):
    k = j['key'].replace('_joint', '_sequential')
    path = route(REFERENCE, arm, dict(key=k))
    code = sha(path)
    require(index[path.relative_to(REFERENCE).as_posix()] == code, path)
    prior = read(path)
    require(prior['arm'] == arm and prior['job'] == dict(j, key=k, policy='sequential') and
            prior['result']['feasible'] and not prior['cutoff'], path)
    q = problem(j).with_options(pool_max=j['cap']).assigned(prior['result']['assignment'])
    return q, prior, code


def extend(q, prior):
    start = perf_counter()
    r = prior['result']
    limit = v11_search.LIMIT-r['info']['iterations']
    stop = start+v11_search.SECONDS-v11_search.MARGIN-prior['wall']
    work = Counter()
    seed = dict(r, audit=audit_solution(q, r))
    require(seed['audit']['valid'] and not q.free_assignment, 'Invalid control start')
    final, moves = v11_pairs.polish(Planner(q), q, seed, stop, work, limit)
    cut = perf_counter() >= stop or work['evaluated'] >= limit
    candidate = v11_search.capture(q, final) if moves else None
    require(not candidate or candidate['assignment'] == r['assignment'], 'Control changed the paid assignment')
    return dict(result=candidate, moves=moves, counts=dict(work), cutoff=cut, extra=perf_counter()-start)


def run(root):
    cfg = settings()
    files = read(REFERENCE/'evidence/files.json')
    root.mkdir(parents=True, exist_ok=False)
    caps.save(root/'plan.json', cfg)
    for arm in cfg['arms']:
        (root/arm/'routes').mkdir(parents=True)
    for i, (arm, j) in enumerate(run_v11.order(cfg), 1):
        q, prior, code = inputs(j, arm, files)
        with isolated():
            rec = extend(q, prior)
        caps.save(route(root, arm, j), dict(key=j['key'], arm=arm, prefix_sha256=code, **rec))
        if not i % 245:
            print(i, arm, flush=True)


def replay(root, check=False):
    cfg, files = settings(), read(REFERENCE/'evidence/files.json')
    require(read(root/'plan.json') == cfg and len(list(root.glob('*/routes/*.json'))) == 1960, root)
    index = read(JOINT/'evidence/files.json')
    require(all(sha(JOINT/x) == index[x] for x in ('plan.json', 'audit/runs.csv')), JOINT)
    joint = {(r['arm'], r['key']): r for r in rows(JOINT/'audit/runs.csv')}
    data, results, by_key = [], [], {}
    for arm, j in run_v11.order(cfg):
        k = j['key']
        q, prior, code = inputs(j, arm, files)
        rec = read(route(root, arm, j))
        before = prior['result']
        r = rec['result'] or before
        require(rec['key'] == k and rec['arm'] == arm and rec['prefix_sha256'] == code and
                r['assignment'] == before['assignment'] and bool(rec['moves']) == bool(rec['result']), k)
        original = measure(q, before, j)
        value = measure(q, r, j, True) if rec['result'] else original
        price = original['objective']
        for m in rec['moves']:
            require(m['objective'] < price-EPS, k)
            price = m['objective']
        require(abs(value['objective']-price) < EPS and rec['extra'] > 0, k)
        wall = prior['wall']+rec['extra']
        iterations = before['info']['iterations']+v11_search.spent(Counter(rec['counts']))
        control = dict(policy='sequential', feasible=1, cost=price, assignment=value['assignment'],
                       pool=value['pool'], e1=value['e1_km']*j['e1_rate'], e2=value['e2_km']*j['e2_rate'])
        entry = joint[arm, k]
        candidate = dict(entry, **{field: float(entry[field]) for field in ('cost', 'e1', 'e2', 'pool')})
        comparison = panel.compare(j, candidate, control)
        results.append(comparison)
        row = dict(comparison, initial=original['objective'], control_gain=original['objective']-price,
                   previous_seconds=prior['wall'], extra=rec['extra'], wall=wall, iterations=iterations,
                   late=int(wall > cfg['seconds']), cutoff=int(rec['cutoff']), focus=int(entry['focus']),
                   same_map_focus=int(entry['same_map_focus']), final=identity(r, q), work=signature(rec['counts']))
        data.append(row)
        by_key[arm, k] = row
    pairs = [(by_key['forward', j['key']], by_key['reverse', j['key']]) for j in cfg['tasks']]
    stats = dict(n=len(data), seconds=timings([r['wall'] for r in data]),
                 same_work=sum(a['work'] == b['work'] for a, b in pairs),
                 same_final=sum(a['final'] == b['final'] for a, b in pairs),
                 excess=sum(t['iterations'] > cfg['iterations'] for t in data),
                 late=sum(t['late'] for t in data), cutoff=sum(t['cutoff'] for t in data),
                 persistent=len(list(panel.persistent(results))))
    seal(root, {'runs.csv': csv(data), 'groups.csv': csv(list(panel.summarize(results))),
                'summary.json': json_bytes(stats)}, ('v11_control', 'audit_panel_acceptance', 'audit_routes'), check)
    print(stats, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not args.check:
        run(args.root)
    replay(args.root, args.check)
