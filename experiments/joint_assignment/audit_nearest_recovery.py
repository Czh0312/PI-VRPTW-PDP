"""Replay the fixed-site V5 prefix, fallback seeds, improved candidates and final costs."""
import argparse
from collections import Counter
from math import inf
from pathlib import Path

from models.common.cycle.assignment import input_assignment
from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_acceptance, audit_fair, nearest_recovery as policy
from .audit_gap import csv, matrices, outcome, DATA
from .audit_routes import measure
from .audit_stable_freight import seal, timings
from .common import EPS
from .gap_panel import ARCHIVE, problem, read, require, route, sha
from .stable_seed import identity, signature


def check(rec, j, a, p, cfg):
    k = j['key']
    n = cfg['arms'].index(a)+1
    prefix = rec['prefix']
    control, _, _, phases = audit_acceptance.replay(
        dict(prefix, repeat=n, job=j), j, n, p, None, None,
        dict(cfg, finalists=1, alns_steps=policy.stable_search.ALNS_STEPS))
    q = p.with_options(free_assignment=False, pool_max=j['cap'])
    home = input_assignment(q)
    old = prefix['result']['info']
    base = old.get('objective')
    r = rec['result']
    info = r['info']
    work = info['dispatch']
    trials, runs = rec['candidates'], rec['runs']
    missing = not control['initial_feasible']
    require(rec['job'] == j and rec['arm'] == a and not rec['cutoff'] and not control['cutoffs']
            and not control['seed_timeout'] and not prefix['construction'].get('recovery_cutoff')
            and 0 < prefix['wall'] <= rec['search_seconds'] < j['seconds']-cfg['margin']
            and rec['search_seconds'] <= info['runtime'] <= rec['wall'] <= j['seconds']
            and 0 < prefix['cpu'] <= rec['cpu'] <= rec['wall']+.01 and prefix['first_seconds'] == 0
            # Spawn imports the -m entry point as __mp_main__. plan() pins the actual source.
            and info['method'] == r['solver'] == 'nearest_recovery'
            and r['solver_module'] in (policy.__name__, '__mp_main__')
            and r['feasible'] and r['assignment'] == home and not info['free_assignment']
            and info['partial_collection'] and info['seed'] == cfg['seed'] and
            (missing or (not trials and not runs and not rec['prefix_moves'] and work == {'evaluated': 0})), k)
    steps = sum(len(t['costs']) for t in runs)*policy.stable_search.ALNS_STEPS
    require(len(trials) <= cfg['attempts'] and all(type(v) is int and v >= 0 for v in work.values())
            and work.get('insertions', 0) <= cfg['passes']*cfg['moves']*(len(runs)+int(base is not None))
            and work.get('projections', 0) >= len(trials)+work.get('insertions', 0)
            and steps == work.get('alns_tried', 0) and work['evaluated'] == work.get('decodes', 0)+work.get('projections', 0)
            and info['iterations'] == old['iterations']+steps+work['evaluated'] <= cfg['iterations']
            and info['evaluations'] == old['evaluations']+work['evaluated'] <= cfg['iterations'], k)
    prices, unique, improvements = [], {}, []
    best = base if base is not None else inf

    def offer(stage, cost):
        nonlocal best
        require(0 < cost < inf, k)
        if cost < best-EPS:
            best = cost
            improvements.append((stage, cost))

    for i, t in enumerate(trials):
        if t:
            unique.setdefault(t['seed_id'], i)
            offer('recovery', t['objective'])
    ranks = sorted(unique.values(), key=lambda i: trials[i]['objective'])[:cfg['beam']]
    require([t['index'] for t in runs] == ranks and bool(runs) == missing, k)

    def inserts(moves, price):
        require(len(moves) <= cfg['passes'], k)
        for value in moves:
            require(value < price-EPS, k)
            offer('insert', value)
            price = value
        return price

    for t in runs:
        trial = trials[t['index']]
        require(t['initial']['assignment'] == t['final']['assignment'] == home
                and identity(t['initial'], q) == trial['seed_id'] and 1 <= len(t['costs']) <= cfg['rounds'], k)
        price = measure(q, t['initial'], j, True)['objective']
        require(abs(price-trial['objective']) < EPS, k)
        prices.append(price)
        for value in t['costs']:
            require(value <= price+EPS, k)
            offer('refine', value)
            price = value
        price = inserts(t['moves'], price)
        require(abs(measure(q, t['final'], j, True)['objective']-price) < EPS, k)
    if base is not None:
        inserts(rec['prefix_moves'], base)
    else:
        require(not rec['prefix_moves'], k)
    earlier = old['incumbent_history']
    hist = info['incumbent_history']
    require(hist[:len(earlier)] == earlier and len(hist) == len(earlier)+len(improvements), k)
    tick = prefix['wall']
    for item, (stage, price) in zip(hist[len(earlier):], improvements):
        require(item['stage'] == stage and abs(item['objective']-price) < EPS
                and tick <= item['seconds'] <= rec['search_seconds'], k)
        tick = item['seconds']
    final = measure(q, r, j)
    token = identity(r, q)
    require(abs(final['objective']-best) < EPS and abs(info['objective']-best) < EPS
            and (improvements or token == control['final_id']), k)
    work_id = signature([control['initial_id'], control['final_id'], old['iterations'], old['evaluations'],
                         {k: v for k, v in old['dispatch'].items() if k != 'stages' and
                          not k.endswith(('_wall', '_seconds'))},
                         [{k: v for k, v in t.items() if k not in ('seconds', 'repeat')} for t in phases],
                         trials, runs, rec['prefix_moves'], work])
    return dict(key=k, arm=a, case=j['case'], pct=j['labels'][0], cap=j['cap'], missing_start=int(missing),
                prefix_final=int(base is not None), prefix_id=control['final_id'], prefix_cost=base,
                prefix_trials=phases[0]['tried'], prefix_evaluations=old['evaluations'],
                candidates=len(trials), feasible_seeds=len(unique), finalists=len(runs),
                best_start=min(prices) if prices else control['initial_cost'], final_id=token, work_id=work_id,
                result=outcome(best-base) if base is not None else 'recovered',
                saving=base-best if base is not None else None, cost=best, pool=final['pool'],
                trucks=final['trucks'], vans=final['vans'], iterations=info['iterations'],
                evaluations=info['evaluations'], prefix_wall=prefix['wall'], wall=rec['wall'], cutoff=int(rec['cutoff']))


def verify(root):
    cfg = policy.plan()
    require(read(root/'plan.json') == cfg and len(list(root.glob('*/routes/*.json'))) == 280, 'Plan or run count')
    hashes = read(ARCHIVE/'evidence/files.json')
    for name in ('audit/probe.csv', 'audit/missing_starts.csv'):
        require(sha(ARCHIVE/name) == hashes[name], name)
    history = {r['key']: r for r in rows(ARCHIVE/'audit/probe.csv')}
    witnesses = {r['key']: r for r in rows(ARCHIVE/'audit/missing_starts.csv')
                 if r['v1_witness'] == '1' and r['repeat'] == '1'}
    v1 = audit_acceptance.reference()
    runs, pairs, index = [], [], {}
    for j in cfg['tasks']:
        k = j['key']
        prior = history[k]
        p = problem(j)
        matrices(p, rows(DATA/j['file']))
        name = 'routes/'+k+'.json'
        path = audit_acceptance.BASE/name
        require(sha(path) == v1[name], name)
        old = read(path)
        require(old['job'] == j, name)
        cost = None
        if old['result'] and old['result']['feasible']:
            fixed = p.with_options(pool_max=j['cap'], free_assignment=False)
            cost = measure(fixed, old['result'], j)['objective']
        if k in witnesses:
            require(v1[name] == witnesses[k]['v1_sha'] and abs(cost-float(witnesses[k]['v1_objective'])) < EPS, k)
        pair = dict(key=k, case=j['case'], pct=j['labels'][0], cap=j['cap'],
                    historical_missing=1-int(prior['v5_initial_1']), historical_failed=1-int(prior['v5_final_1']),
                    v1_cost=cost)
        for a in cfg['arms']:
            path = route(root, a, j)
            rec = read(path)
            row = check(rec, j, a, p, cfg)
            runs.append(row)
            index[a, k] = dict(wall=rec['wall'], cpu=rec['cpu'], cutoff=rec['cutoff'], sha256=sha(path))
            pair.update({a+'_'+t: row[t] for t in ('missing_start', 'prefix_id', 'prefix_cost', 'best_start',
                                                    'final_id', 'cost', 'work_id', 'result', 'wall')})
        for tag in ('prefix_id', 'final_id', 'cost', 'work_id', 'result'):
            pair['same_'+tag] = int(pair['forward_'+tag] == pair['reverse_'+tag])
        pair['vs_v1'] = outcome(pair['forward_cost']-cost) if cost is not None else 'unpaired'
        pairs.append(pair)
    admission = audit_fair.check_waves(root, cfg, 'dispatch', index)
    summary = []
    for a in cfg['arms']:
        for group in ('all', 100, 80, 60, 50):
            data = [r for r in runs if r['arm'] == a and group in ('all', r['pct'])]
            results = Counter(r['result'] for r in data)
            summary.append(dict(arm=a, group=group, n=len(data), missing_start=sum(r['missing_start'] for r in data),
                                recovered=results['recovered'], win=results['win'], tie=results['tie'], loss=results['loss'],
                                saved_on_common=sum(r['saving'] or 0 for r in data), final=sum(r['cost'] for r in data)))
    stats = dict(pairs=len(pairs), verified=len(runs), cutoff=sum(r['cutoff'] for r in runs),
                 same={k: sum(r[k] for r in pairs) for k in pairs[0] if k.startswith('same_')},
                 vs_v1=dict(Counter(t['vs_v1'] for t in pairs)),
                 seconds=timings([r['wall'] for r in runs]), max_iterations=max(r['iterations'] for r in runs),
                 waves=len(admission), max_load=max(r['peak_load'] for r in admission))
    stats['stable'] = all(v == len(pairs) for v in stats['same'].values()) and not stats['cutoff']
    tables = {'runs.csv': csv(runs), 'pairs.csv': csv(pairs), 'groups.csv': csv(summary),
              'missing.csv': csv([r for r in pairs if r['historical_missing']]),
              'recovered.csv': csv([r for r in pairs if r['historical_failed']]),
              'admission.csv': csv(admission), 'stability.json': json_bytes(stats)}
    return tables, stats


def report(root, check_files=False):
    tables, stats = verify(root)
    seal(root, tables, ('audit_nearest_recovery', 'audit_acceptance',
                        'audit_search', 'audit_routes', 'audit_fair', 'audit_stable_freight'), check_files)
    print(stats, flush=True)
    require(stats['stable'], 'Recheck prefix and recovery stability')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    report(args.root, args.check)
