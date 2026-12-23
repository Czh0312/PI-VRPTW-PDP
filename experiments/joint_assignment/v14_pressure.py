"""Paired wall-clock losses on the 12 V13 stress cases and the two interrupted freight jobs."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager, ExitStack
from pathlib import Path
from time import perf_counter, sleep

from tools.data.build_jakarta_v2 import json_bytes
from . import (audit_v14 as audit, run_v12 as protocol, run_v14 as run, v12_pressure as stages,
               v13_pressure as previous, v14_search as solver)
from .audit_gap import csv, outcome
from .audit_stable_freight import seal, timings
from .gap_panel import caps, problem, read, require, route, source, threads

GROUPS = {'tight': stages.MODES, 'large': previous.MODES, 'freight': previous.MODES}
FIELDS = ('start_id', 'work_id', 'final_id', 'first_id', 'candidates_id', 'iterations')


def settings():
    cfg, old = run.settings(), previous.settings()
    delays = dict(old['delay'])
    groups = {j['key']: 'tight' if j['scenario'] == 'tight' else 'large' for j in old['tasks']}
    for r in audit.verified(audit.PREVIOUS, audit.DIGEST, 'audit/freight.csv'):
        if int(r['cutoff']):
            key = r['key'].removesuffix('sequential')+'joint'
            require(key not in groups and r['arm'] == 'reverse', key)
            groups[key] = 'freight'
            delays[key] = float(r['wall'])-float(r['cpu'])
    jobs = [j for j in cfg['tasks'] if j['key'] in groups]
    require(len(jobs) == len(groups) == len(delays) == 14 and min(delays.values()) > 0, 'Delay cases')
    return dict(cfg, tasks=jobs, workers=2, policies=list(stages.POLICIES), delay=delays, groups=groups,
                shares=list(stages.FRACTIONS), modes={k: list(v) for k, v in GROUPS.items()},
                history=[old['tight_reference'], old['previous'], old['first'], audit.DIGEST],
                hooks={n: source(n) for n in ('v12_pressure', 'v13_pressure', 'v14_pressure')})


def order(cfg):
    for a in protocol.ARMS:
        forward = a == 'forward'
        tasks = cfg['tasks'] if forward else cfg['tasks'][::-1]
        policies = cfg['policies'] if forward else cfg['policies'][::-1]
        for i, j in enumerate(tasks):
            kind = cfg['groups'][j['key']]
            modes = cfg['modes'][kind]
            for mode in (modes if i % 2 == 0 else modes[::-1]):
                delay = {'normal': 0., 'three_seconds': 3., 'observed': cfg['delay'][j['key']]}[mode]
                yield a, kind, mode, delay, [dict(j, policy=m, key=j['key'].removesuffix('joint')+m)
                                              for m in policies]


@contextmanager
def pause_initial(policy, delay, log):
    # On the control the clock must already be running on the 3-second subproblem.
    module, name = (solver, 'screened') if policy == 'sequential' else (solver.search.joint, 'joint_seed')
    fn = getattr(module, name)

    def charge(*args, **kwargs):
        tick = perf_counter()
        if delay:
            sleep(delay)
        log.append(dict(stage='initial', requested=delay, elapsed=perf_counter()-tick))
        return fn(*args, **kwargs)

    with solver.search.bindings((module, name, charge)):
        yield


def worker(job, arm, lane, kind, delay):
    log = []
    if kind == 'tight':
        hook = stages.inject(delay, log)
    elif kind == 'large':
        hook = previous.pause_rebuild(job['policy'], delay, log)
    else:
        hook = pause_initial(job['policy'], delay, log)
    with hook:
        raw = run.task(job, arm, lane)
    return dict(raw, pauses=log)


def experiment(root):
    cfg = settings()
    root.mkdir(parents=True, exist_ok=False)
    caps.save(root/'plan.json', cfg)
    for mode in stages.MODES:
        for arm in protocol.ARMS:
            (root/mode/arm/'routes').mkdir(parents=True)
    threads()
    ctx = protocol.mp.get_context('spawn')
    barrier = ctx.Barrier(2)
    with ExitStack() as stack:
        pools = [stack.enter_context(ProcessPoolExecutor(1, mp_context=ctx, initializer=protocol.initialise,
                                                        initargs=(barrier,))) for _ in range(2)]
        for i, (a, kind, mode, delay, jobs) in enumerate(order(cfg), 1):
            pending = [pool.submit(worker, j, a, lane, kind, delay) for lane, (pool, j) in enumerate(zip(pools, jobs))]
            records = [f.result() for f in pending]
            for j, rec in zip(jobs, records, strict=True):
                caps.save(route(root/mode, a, j), rec)
            if i % 10 == 0 or any(t['cutoff'] for t in records):
                print(i, a, jobs[0]['key'], mode, [(round(t['wall'], 3), t['cutoff']) for t in records], flush=True)


def verify_pause(raw, row, first, delay, kind, shares):
    log = raw['pauses']
    names = {'tight': ['trajectory', 'dispatch', 'polish'], 'freight': ['initial'], 'large': ['refine']}[kind]
    ratios = shares if kind == 'tight' else [1.]
    ix = [names.index(t['stage']) for t in log]
    paused = sum(t['elapsed'] for t in log)
    require(ix == sorted(set(ix)) and (row['cutoff'] or len(ix) == len(names))
            and all(t['elapsed']+.001 >= t['requested'] == delay*ratios[i] for i, t in zip(ix, log))
            and row['cpu']+paused <= row['wall']+.03, row['key'])
    if first and kind == 'freight':
        require(first['cpu']+paused <= first['wall']+.03 and first['supply_end']+.001 >= paused,
                'Freight loss outside the paid subproblem')
    return paused


def replay(root, check=False):
    cfg = settings()
    require(read(root/'plan.json') == cfg and len(list(root.glob('*/*/routes/*.json'))) == 136, root)
    records, index = [], {}
    for a, kind, mode, delay, jobs in order(cfg):
        batch = {}
        for lane, j in enumerate(jobs):
            raw = read(route(root/mode, a, j))
            r, f, events, _ = audit.examine(problem(j), j, a, raw, cfg)
            paused = verify_pause(raw, r, f, delay, kind, cfg['shares'])
            require(r['lane'] == lane, j['key'])
            r.update(mode=mode, group=kind, requested=delay, paused=paused,
                     first_late=f['late'] if f else 0, first_cut=f['cutoff'] if f else 0,
                     first_excess=f['excess'] if f else 0, quota=f['quota'] if f else 1,
                     polish_start=next(t['start'] for t in events if t['stage'] == 'polish'),
                     polish_end=events[-1]['end'])
            records.append(r)
            index[mode, a, j['key']] = batch[j['policy']] = r
        x, y = batch['joint'], batch['sequential']
        require(x['pid'] != y['pid'] and min(x['end'], y['end']) > max(x['start'], y['start']), a)
        for r in batch.values():
            r.update(spread=abs(x['start']-y['start']), joint_vs_control=outcome(x['cost']-y['cost']))
    require(len(index) == len(records) == 136, root)
    for t in records:
        base = index['normal', t['arm'], t['key']]
        other = index[t['mode'], 'forward' if t['arm'] == 'reverse' else 'reverse', t['key']]
        require(other['lane'] != t['lane'], t['key'])
        t['extra_cost'] = t['cost']-base['cost']
        for field in FIELDS:
            t['same_'+field] = int(t[field] == base[field])
        t['consistent'] = int(all(t[k] == other[k] == base[k] for k in FIELDS))
    summary = {}
    for group, modes in GROUPS.items():
        for mode in modes:
            data = [t for t in records if t['group'] == group and t['mode'] == mode]
            summary[group+'_'+mode] = dict(seconds=timings([t['wall'] for t in data]),
                spread=max(t['spread'] for t in data), protected=sum(t['protected'] for t in data),
                consistent=sum(t['consistent'] for t in data),
                outcomes=dict(Counter(t['joint_vs_control'] for t in data if t['policy'] == 'joint')),
                **{k: sum(t[k] for t in data) for k in data[0] if k.startswith('same_') or k in
                   ('cutoff', 'late', 'excess', 'first_late', 'first_cut', 'first_excess')})
    accepted = all(t['consistent'] and t['protected'] and t['quota'] and t['spread'] <= cfg['start_tolerance']
                   and not any(t[k] for k in ('cutoff', 'late', 'excess', 'first_late', 'first_cut', 'first_excess'))
                   for t in records)
    result = dict(runs=len(records), passed=accepted, groups=summary, criterion=cfg['freeze'][-1])
    seal(root, {'runs.csv': csv(records), 'summary.json': json_bytes(result)},
         ('v14_pressure', 'v13_pressure', 'v12_pressure', *audit.MODULES), check)
    print('Delay test', accepted, [(k, v['cutoff'], v['consistent']) for k, v in summary.items()])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not args.check:
        experiment(args.root)
    replay(args.root, args.check)
