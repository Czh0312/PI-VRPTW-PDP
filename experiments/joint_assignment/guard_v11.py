"""Pair the same V11 solver under per-job admission, with no queued follow-up on a busy worker."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import perf_counter, sleep

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_v11, run_repair, run_v11, v11_control
from .audit_gap import csv, outcome
from .audit_stable_freight import seal, timings
from .gap_panel import caps, problem, read, require, route, sha, source, threads

PANEL = v11_control.JOINT


def settings():
    cfg = run_v11.settings()
    manifest = read(PANEL/'evidence/files.json')
    for f in ('plan.json', 'audit/runs.csv', 'audit/differences.csv'):
        require(manifest[f] == sha(PANEL/f), f)
    require(read(PANEL/'plan.json') == cfg, 'Guarded study drift')
    keys = {t['key'] for t in rows(PANEL/'audit/differences.csv')}
    for r in rows(PANEL/'audit/runs.csv'):
        if (int(r['same_map_focus']) or int(r['old_cut']) or int(r['cutoff']) or
                float(r['seed_seconds']) >= .64 or
                float(r['wall']) > 3.75 or r['vs_control'] == 'loss' or r['vs_previous'] == 'loss' or
                (int(r['focus']) and r['orders'] == '50')):
            keys.add(r['key'])
    jobs = [j for j in cfg['tasks'] if j['key'] in keys]
    require(len(jobs) == len(keys) and jobs, 'Probe scope')
    return dict(cfg, tasks=jobs, chunk=1, guard=source('guard_v11'), reference=sha(PANEL/'evidence/files.json'))


def slow_after(results):
    return not results or any(t['cutoff'] or t['wall'] > 3. or t['wall'] > 1.5*t['cpu'] for t in results)


def width(reading, slow, previous=None):
    load, busy, cores = (reading[k] for k in ('load', 'busy', 'cores'))
    if busy is None or busy >= 55 or load >= 2*cores:
        return 0
    # A stale one-minute average can persist after the competing process exits.
    # Require two quiet CPU samples and admit at most one task in this band.
    if load >= 1.5*cores:
        return int(busy < 38 and previous is not None and previous['busy'] is not None
                   and previous['busy'] < 38 and previous['load'] < 2*cores)
    if slow or busy >= 38 or load >= cores:
        return 1
    return 2 if busy >= 28 or load >= .8*cores else 3


def run(root, resume=False):
    cfg = settings()
    logs = root/'dispatch'
    if not resume:
        root.mkdir(parents=True, exist_ok=False)
        caps.save(root/'plan.json', cfg)
        logs.mkdir()
        for a in cfg['arms']:
            (root/a/'routes').mkdir(parents=True)
    require(cfg == read(root/'plan.json'), 'Changed run')
    previous = sorted(logs.glob('*.json'))
    require(not resume or (previous and not read(previous[-1])['slots']), 'Only resume deferred batches')
    todo = run_v11.order(cfg)
    for f in previous:
        wave = read(f)
        for t in wave['results']:
            a, j = todo.pop(0)
            require(t['key'] == j['key'] and a == wave['arm'] and t['sha256'] == sha(route(root, a, j)), f)
    slow, i, quiet = resume, len(previous), None
    threads()
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        while todo:
            start, readings, arm = perf_counter(), [], todo[0][0]
            while True:
                reading = run_repair.pressure()
                slots = width(reading, slow, readings[-1] if readings else quiet)
                wait = perf_counter()-start
                readings.append(dict(reading, slots=slots, elapsed=wait))
                if slots or wait >= 60:
                    break
                sleep(1.)
            tick = perf_counter()
            pending = [pool.submit(run_v11.solve, root, a, j) for a, j in todo[:slots] if a == arm]
            results = [f.result() for f in pending]
            caps.save(logs/f'{i:04}.json', dict(arm=arm, readings=readings, slots=slots, wait=wait, slow=slow,
                       next_key=todo[0][1]['key'], elapsed=perf_counter()-tick, results=results))
            if not slots:
                raise SystemExit('Deferred. Continue with --resume.')
            del todo[:len(results)]
            i += 1
            slow = slow_after(results)
            quiet = None if slow else readings[-1]
            if not todo or i % 10 == 0:
                print(i, len(todo), 'left', flush=True)


def replay(root, check=False):
    cfg = settings()
    todo = run_v11.order(cfg)
    require(cfg == read(root/'plan.json') and len(list(root.glob('*/routes/*.json'))) == len(todo), root)
    old = {(t['arm'], t['key']): t for t in rows(PANEL/'audit/runs.csv')}
    records, logs, paired = [], [], {}
    slow, quiet = False, None
    for i, path in enumerate(sorted((root/'dispatch').glob('*.json'))):
        w = read(path)
        readings, slots = w['readings'], w['slots']
        require(path.name == f'{i:04}.json' and w['slow'] == slow and w['next_key'] == todo[0][1]['key']
                and w['arm'] == todo[0][0] and all(s['slots'] == width(s, slow, readings[n-1] if n else quiet)
                                                   for n, s in enumerate(readings))
                and not any(s['slots'] for s in readings[:-1]) and readings[-1]['slots'] == slots
                and w['wait'] == readings[-1]['elapsed'] and (slots or w['wait'] >= 60), path)
        jobs = [(a, j) for a, j in todo[:slots] if a == w['arm']]
        for (a, j), item in zip(jobs, w['results'], strict=True):
            f = route(root, a, j)
            r = read(f)
            row, _ = audit_v11.examine(problem(j), j, a, r)
            require(item == dict(key=j['key'], wall=r['wall'], cpu=r['cpu'], cutoff=r['cutoff'], sha256=sha(f))
                    and item['wall'] <= w['elapsed']+.001, path)
            ref = old[a, j['key']]
            row.update(original=float(ref['cost']), original_cutoff=int(ref['cutoff']),
                       focus=int(ref['focus']), same_map_focus=int(ref['same_map_focus']), old_cut=int(ref['old_cut']),
                       original_wall=float(ref['wall']), original_seed=float(ref['seed_seconds']),
                       control=float(ref['control']), gap=row['cost']-float(ref['control']),
                       match=int(ref['final_id'] == row['final_id']), vs_control=outcome(row['cost']-float(ref['control'])))
            records.append(row)
            paired[a, j['key']] = row
        logs.append(dict(batch=i, slots=slots, wait=w['wait'], load=readings[-1]['load'],
                         busy=readings[-1]['busy'], slow=int(slow)))
        slow = slow_after(w['results'])
        quiet = None if slow else readings[-1]
        del todo[:len(jobs)]
    require(not todo, 'Incomplete guarded run')
    stats = dict(n=len(records), seconds=timings([r['wall'] for r in records]), cases=len(cfg['tasks']),
                 slots=dict(Counter(t['slots'] for t in logs)), wait=sum(t['wait'] for t in logs),
                 peak_load=max(t['load'] for t in logs), outcomes=dict(Counter(t['vs_control'] for t in records)),
                 iterations=max(t['iterations'] for t in records), dual=sum(t['slots'] == 2 for t in records),
                 **{k: sum(t[k] for t in records) for k in
                    ('cutoff', 'seed_cut', 'locked_seed_cut', 'late', 'match', 'original_cutoff')})
    for k in ('start_id', 'work_id', 'final_id', 'candidates_id', 'locked_start'):
        stats['same_'+k] = sum(paired['forward', j['key']][k] == paired['reverse', j['key']][k] for j in cfg['tasks'])
    seal(root, {'runs.csv': csv(records), 'batches.csv': csv(logs), 'summary.json': json_bytes(stats)},
         ('guard_v11', 'audit_v11', 'audit_routes'), check)
    print(stats, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--resume', action='store_true')
    group.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not args.check:
        run(args.root, args.resume)
    replay(args.root, args.check)
