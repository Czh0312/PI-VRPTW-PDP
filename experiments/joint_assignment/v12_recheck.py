"""Matched rechecks of flagged V12 cases. Keep the full panel intact.

For ordinary and multi-box 50 only, let every distinct retained timetable
use the final V11 neighbourhood before choosing the winner. All work,
including the original V12 solve, is on the same six-second clock.
"""
import argparse
from collections import Counter
from pathlib import Path
from time import perf_counter, process_time

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_v12 as audit, run_v12 as run, v12_search as search
from .audit_gap import csv, outcome
from .audit_routes import measure
from .audit_stable_freight import seal, timings
from .common import EPS
from .gap_panel import ARCHIVE, problem, read, require, sha, source
from .stable_seed import identity, signature

PRIMARY = ARCHIVE.parent/'m6_v12_fair_20261218'
basic_task = run.task


def settings():
    cfg = run.settings()
    manifest = read(PRIMARY/'evidence/files.json')
    targets = set()
    for name in ('flagged', 'differences', 'comparisons', 'runs'):
        path = PRIMARY/'audit'/(name+'.csv')
        require(sha(path) == manifest['audit/'+path.name], path)
        for r in rows(path):
            if name == 'comparisons' and r['result'] != 'loss':
                continue
            if name == 'runs' and (int(r['initial']) and r['vs_prior'] != 'loss' and
                                   float(r['spread']) <= cfg['start_tolerance']):
                continue
            targets.add(r['key'].rsplit('_', 1)[0]+'_joint')
    subset = [j for j in cfg['tasks'] if j['key'] in targets]
    require(len(subset) == len(targets) and subset and cfg == read(PRIMARY/'plan.json'), 'Recheck scope')
    return dict(cfg, tasks=subset, followup=source('v12_recheck'), reference=sha(PRIMARY/'evidence/files.json'))


def options(p, core):
    seen = {identity(core['result'], p)}
    for slot, record in enumerate([core['v9'], *core['candidates']]):
        value = record['result']
        token = identity(value, p)
        if token not in seen:
            seen.add(token)
            yield slot, value


def expanded(p, base, start):
    cpu = process_time()
    stop = start+search.SECONDS-search.MARGIN
    original = base['result']
    winner, selected, price = original, -1, original['info']['objective']
    used, cut = base['iterations'], base['cutoff']
    trials = []
    for slot, value in options(p, base['core']):
        if cut or perf_counter() >= stop or used >= search.LIMIT:
            cut = True
            break
        q = p.assigned(value['assignment'])
        trial = search.finish(p, q, 'joint', value, start, used, False)
        used, cut = trial['iterations'], trial['cutoff']
        trials.append(dict(slot=slot, **trial))
        if trial['result']['info']['objective'] < price-EPS:
            winner = trial['result']
            selected, price = slot, winner['info']['objective']
    return dict(result=winner, selected=selected, trials=trials, iterations=used, cutoff=cut,
                wall=perf_counter()-start, cpu=base['cpu']+process_time()-cpu, base=base)


def task(j, arm, lane):
    if j['policy'] != 'joint' or j['orders'] != 50 or j['scenario'] == 'tight':
        return basic_task(j, arm, lane)
    p = problem(j).with_options(free_assignment=True, pool_max=j['cap'])
    with run.panel_acceptance.isolated():
        run._BARRIER.wait(timeout=60)
        begin = perf_counter()
        base = search.solve(p, 'joint')
        end = perf_counter()
        base.update(arm=arm, lane=lane, job=j, begin=begin, end=end, pid=run.os.getpid())
        result = expanded(p, base, begin)
    return dict(arm=arm, lane=lane, job=j, pid=base['pid'], begin=begin, end=perf_counter(), **result)


def run_cases(root, resume=False):
    # Only change the submitted worker, keeping the frozen admission and logging protocol.
    run.task = task
    try:
        run.run(root, settings(), resume)
    finally:
        run.task = basic_task


def verify(p, j, raw, base):
    choice, price, best = -1, base['result']['info']['objective'], base['result']
    available = list(options(p, base['core']))
    used = base['iterations']
    require(raw['begin'] == base['begin'] and raw['end'] >= base['end'] and raw['wall'] >= base['wall']
            and raw['cpu'] >= base['cpu'] and raw['wall'] <= raw['end']-raw['begin']+.001
            and len(raw['trials']) <= len(available)
            and (raw['cutoff'] or len(raw['trials']) == len(available)), j['key'])
    for (slot, seed), trial in zip(available, raw['trials']):
        fixed = p.assigned(seed['assignment'])
        old = measure(fixed, seed, j, True)['objective']
        value = measure(p, trial['result'], j)['objective']
        used += audit.work(trial['counts'])
        require(trial['result']['assignment'] == seed['assignment'] and slot == trial['slot']
                and abs(old-trial['before']) < EPS and value <= old+EPS and used == trial['iterations']
                and (not trial['cutoff'] or raw['cutoff']) and trial['search_seconds'] <= raw['wall'], j['key'])
        if value < price-EPS:
            choice, price, best = slot, value, trial['result']
    require(raw['selected'] == choice and raw['result'] == best and raw['iterations'] == used and
            (not base['cutoff'] or raw['cutoff']), j['key'])


def replay(root, check=False):
    cfg = settings()
    n = len(cfg['tasks'])
    require(cfg == read(root/'plan.json') and len(list(root.glob('*/routes/*.json'))) == n*6 and
            len(list((root/'dispatch').glob('*.json'))) == n*2, root)
    refs = audit.history()
    old = {(t['arm'], t['key']): t for t in rows(PRIMARY/'audit/runs.csv')}
    data, results, slow = [], {}, False
    for i, (arm, group) in enumerate(run.tasks(cfg)):
        raw, wave, slow = audit.dispatch(root, i, arm, group, slow)
        batch = {}
        p = problem(group[0]).with_options(free_assignment=True, pool_max=group[0]['cap'])
        for j, r in zip(group, raw, strict=True):
            base = r.get('base', r)
            row, _ = audit.examine(p, j, arm, base, cfg, refs[-1])
            if 'base' in r:
                verify(p, j, r, base)
            key = j['key']
            ref = old[arm, key]
            final = identity(r['result'], p)
            trace = signature([row['work_id'], [t['counts'] for t in r.get('trials', [])]])
            summary = dict(arm=arm, key=key, policy=j['policy'], original=float(ref['cost']),
                           original_cut=int(ref['cutoff']), initial=row['start_id'], work_id=trace, final_id=final,
                           baseline=row['cost'], cost=r['result']['info']['objective'], selected=r.get('selected', -1),
                           wall=r['wall'], cpu=r['cpu'], cutoff=int(r['cutoff']), iterations=r['iterations'],
                           late=int(r['wall'] > cfg['seconds']), spread=wave['spread'])
            batch[j['policy']] = summary
            results[arm, key] = summary
            data.append(summary)
        for item in batch.values():
            item['joint_vs_control'] = outcome(batch['joint']['cost']-batch['sequential']['cost'])
            item['without_extra'] = outcome(batch['joint']['baseline']-batch['sequential']['baseline'])
    joint = [r for r in data if r['policy'] == 'joint']
    stats = dict(n=n, runs=len(data), seconds=timings([r['wall'] for r in data]),
                 cutoff=sum(t['cutoff'] for t in data), late=sum(t['late'] for t in data),
                 iterations=max(t['iterations'] for t in data), spread=max(t['spread'] for t in data),
                 before=dict(Counter(t['without_extra'] for t in joint)),
                 after=dict(Counter(t['joint_vs_control'] for t in joint)),
                 improved=sum(t['baseline'] > t['cost']+EPS for t in joint))
    for field in ('initial', 'work_id', 'final_id'):
        stats['same_'+field] = sum(t[field] == results['reverse', t['key']][field] for t in data if t['arm']=='forward')
    seal(root, {'runs.csv': csv(data), 'summary.json': json_bytes(stats)},
         ('v12_recheck', 'audit_v12', 'audit_v11', 'audit_routes'), check)
    print(stats, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check', action='store_true')
    modes.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    if not args.check:
        run_cases(args.root, args.resume)
    replay(args.root, args.check)
