"""Independent paired pause tests for historical exceptions. No replacement of panel results."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager, ExitStack
from pathlib import Path
from time import perf_counter, sleep

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import (audit_v13 as audit, run_v12 as protocol, v13_reclaim as run, v12_pressure as previous,
               v13_search as search)
from .audit_gap import csv, outcome
from .audit_stable_freight import seal, timings
from .gap_panel import ARCHIVE, caps, problem, read, require, route, sha, source, threads

MODES = ('normal', 'observed')
POLICIES = ('joint', 'sequential')
V13 = ARCHIVE.parent/'m6_v13_fair_20261219'
FIRST = '9b5064b7d7f589a3030b839911625668976330a55c8bdebf135ca69df9abfe92'


def settings():
    cfg = run.settings()
    old, exceptions = audit.history()
    tight = previous.settings()
    index, path = V13/'evidence/files.json', V13/'audit/flagged.csv'
    require(sha(index) == FIRST and sha(path) == read(index)['audit/flagged.csv'], path)
    recent = rows(path)
    require(len(recent) == 1 and int(recent[0]['cutoff']), 'V13 pressure subset')
    exceptions[recent[0]['key']] = 'V13 cutoff'
    jobs = [j for j in cfg['tasks'] if j['key'] in exceptions]
    delay = dict(tight['delay'])
    delay[recent[0]['key']] = float(recent[0]['wall'])-float(recent[0]['cpu'])
    for j in jobs:
        k = j['key']
        if k not in delay:
            r = old['forward', k]
            delay[k] = float(r['wall'])-float(r['cpu'])
    require(len(jobs) == len(delay) == 12 and min(delay.values()) > 0, 'Pressure subset')
    return dict(cfg, tasks=jobs, workers=2, policies=list(POLICIES), delay=delay, tight_modes=list(previous.MODES),
                shares=list(previous.FRACTIONS), other_modes=list(MODES), previous=audit.DIGEST, first=FIRST,
                tight_reference=tight['historical'], pressure=source('v13_pressure'), hooks=source('v12_pressure'))


def order(cfg):
    for arm in protocol.ARMS:
        sequence = cfg['tasks'] if arm == 'forward' else cfg['tasks'][::-1]
        names = POLICIES if arm == 'forward' else POLICIES[::-1]
        for i, j in enumerate(sequence):
            modes = previous.MODES if j['scenario'] == 'tight' else MODES
            for mode in (modes if i % 2 == 0 else modes[::-1]):
                delay = {'normal': 0., 'three_seconds': 3., 'observed': cfg['delay'][j['key']]}[mode]
                yield arm, mode, delay, [dict(j, key=j['key'].removesuffix('joint')+m, policy=m) for m in names]


@contextmanager
def pause_rebuild(policy, delay, log):
    """Charge the entire lost interval before V9 refinement on both sides."""
    mod = search.repair_search if policy == 'joint' else search.locked_repair
    old = mod.refine

    def wait(*args, **kwargs):
        tick = perf_counter()
        if delay:
            sleep(delay)
        log.append(dict(stage='refine', requested=delay, elapsed=perf_counter()-tick))
        return old(*args, **kwargs)

    with search.bindings((mod, 'refine', wait)):
        yield


def worker(job, arm, lane, delay):
    log = []
    hook = (previous.inject(delay, log) if job['scenario'] == 'tight'
            else pause_rebuild(job['policy'], delay, log))
    with hook:
        raw = run.task(job, arm, lane)
    return dict(raw, pauses=log)


def experiment(root):
    cfg = settings()
    root.mkdir(parents=True, exist_ok=False)
    caps.save(root/'plan.json', cfg)
    for mode in previous.MODES:
        for arm in protocol.ARMS:
            (root/mode/arm/'routes').mkdir(parents=True)
    threads()
    ctx = protocol.mp.get_context('spawn')
    barrier = ctx.Barrier(2)
    with ExitStack() as stack:
        pools = [stack.enter_context(ProcessPoolExecutor(1, mp_context=ctx, initializer=protocol.initialise,
                                                        initargs=(barrier,))) for _ in range(2)]
        for i, (a, mode, delay, jobs) in enumerate(order(cfg), 1):
            pending = [pool.submit(worker, j, a, lane, delay) for lane, (pool, j) in enumerate(zip(pools, jobs))]
            records = [f.result() for f in pending]
            for j, rec in zip(jobs, records, strict=True):
                caps.save(route(root/mode, a, j), rec)
            if i % 7 == 0 or any(t['cutoff'] for t in records):
                print(i, a, jobs[0]['key'], mode, [(round(t['wall'], 3), t['cutoff']) for t in records], flush=True)


def replay(root, check=False):
    cfg = settings()
    require(cfg == read(root/'plan.json') and len(list(root.glob('*/*/routes/*.json'))) == 120, root)
    records, index = [], {}
    for a, mode, delay, jobs in order(cfg):
        batch = {}
        for lane, j in enumerate(jobs):
            raw = read(route(root/mode, a, j))
            row, f, events, _ = audit.examine(problem(j), j, a, raw, cfg)
            tight = j['scenario'] == 'tight'
            stages = ['trajectory', 'dispatch', 'polish'] if tight else ['refine']
            ratios = cfg['shares'] if tight else [1.]
            log = raw['pauses']
            ix = [stages.index(t['stage']) for t in log]
            waited = sum(t['elapsed'] for t in log)
            require(raw['lane'] == lane and ix == sorted(set(ix)) and
                    (row['cutoff'] or len(ix) == len(stages)) and
                    all(t['elapsed']+.001 >= t['requested'] == delay*ratios[i] for i, t in zip(ix, log)) and
                    row['cpu']+waited <= row['wall']+.03, j['key'])
            row.update(mode=mode, group='tight' if tight else 'large', requested=delay, paused=waited,
                       first_late=f['late'] if f else 0, first_cut=f['cutoff'] if f else 0,
                       first_excess=f['excess'] if f else 0,
                       partner_seconds=sum(t['duration'] for t in events if t['stage'] == 'partners'))
            records.append(row)
            index[mode, a, j['key']] = row
            batch[j['policy']] = row
        x, y = batch['joint'], batch['sequential']
        require(x['pid'] != y['pid'] and min(t['end'] for t in batch.values()) > max(t['start'] for t in batch.values()), a)
        for t in batch.values():
            t.update(spread=abs(x['start']-y['start']), joint_vs_control=outcome(x['cost']-y['cost']))
    fields = ('start_id', 'work_id', 'final_id', 'first_id', 'candidates_id')
    for t in records:
        ref = index['normal', t['arm'], t['key']]
        for name in fields:
            t['same_'+name] = int(t[name] == ref[name])
        t['extra_cost'] = t['cost']-ref['cost']
    summary = {}
    for group in ('tight', 'large'):
        for mode in (previous.MODES if group == 'tight' else MODES):
            data = [t for t in records if t['group'] == group and t['mode'] == mode]
            summary[group+'_'+mode] = dict(seconds=timings([t['wall'] for t in data]),
                spread=max(t['spread'] for t in data), protected=sum(t['protected'] for t in data),
                pairs_same=sum(t['final_id'] == index[mode, 'reverse', t['key']]['final_id']
                               for t in data if t['arm'] == 'forward'),
                outcomes=dict(Counter(t['joint_vs_control'] for t in data if t['policy'] == 'joint')),
                **{k: sum(t[k] for t in data) for k in data[0] if k.startswith('same_') or k in
                   ('cutoff', 'late', 'excess', 'first_late', 'first_cut', 'first_excess')})
    require(len(index) == len(records) == 120, 'Repeated sample')
    seal(root, {'runs.csv': csv(records), 'summary.json': json_bytes(summary)},
         ('v13_pressure', 'v12_pressure', *audit.MODULES), check)
    for k, t in summary.items():
        print(k, t['seconds']['n'], 'cuts', t['cutoff'], 'same', t['same_final_id'], 'max', t['seconds']['maximum'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not args.check:
        experiment(args.root)
    replay(args.root, args.check)
