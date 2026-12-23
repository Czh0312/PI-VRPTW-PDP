"""Replay observed V11 off-CPU time as real waits inside V12's unextended clocks."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager, ExitStack
from pathlib import Path
from time import perf_counter, sleep

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_v12 as audit, run_v12 as run, v12_search as search
from .audit_gap import csv, outcome
from .audit_stable_freight import seal, timings
from .gap_panel import ARCHIVE, caps, problem, read, require, route, sha, source, threads
from .panel_acceptance import isolated

OLD = ARCHIVE.parent/'m6_joint_v11_acceptance_20261218'
MODES = ('normal', 'three_seconds', 'observed')
FRACTIONS = (.2, .45, .35)
POLICIES = ('joint', 'sequential')


def settings():
    cfg = run.settings()
    idx = OLD/'evidence/files.json'
    path = OLD/'audit/flagged.csv'
    require(sha(idx) == audit.HISTORY[OLD.name] and sha(path) == read(idx)['audit/flagged.csv'], path)
    lost = {r['key']: float(r['wall'])-float(r['cpu']) for r in rows(path)
            if r['scenario'] == 'tight' and r['orders'] == '50' and int(r['cutoff'])}
    jobs = [j for j in cfg['tasks'] if j['key'] in lost]
    require(len(jobs) == len(lost) == 6 and min(lost.values()) > 3., 'Changed pressure sample')
    return dict(cfg, tasks=jobs, workers=2, modes=list(MODES), delay=lost, shares=list(FRACTIONS),
                source=source('v12_pressure'), historical=sha(path))


def order(cfg):
    for a in run.ARMS:
        seq = cfg['tasks'] if a == 'forward' else cfg['tasks'][::-1]
        for i, job in enumerate(seq):
            for mode in (MODES if i % 2 == 0 else MODES[::-1]):
                delay = {'normal': 0., 'three_seconds': 3., 'observed': cfg['delay'][job['key']]}[mode]
                names = POLICIES if a == 'forward' else POLICIES[::-1]
                yield a, mode, delay, [dict(job, policy=m, key=job['key'].removesuffix('joint')+m) for m in names]


@contextmanager
def inject(delay, log):
    """One wait per phase. A timed-out run never receives a make-up attempt."""
    done = set()
    with ExitStack() as stack:
        def wrap(module, name, index, enabled):
            call = getattr(module, name)

            def pause(*args, **kwargs):
                if index not in done and enabled(*args, **kwargs):
                    done.add(index)
                    wait = delay*FRACTIONS[index]
                    t = perf_counter()
                    if wait:
                        sleep(wait)
                    log.append(dict(stage=name, requested=wait, elapsed=perf_counter()-t))
                return call(*args, **kwargs)
            stack.callback(setattr, module, name, call)
            setattr(module, name, pause)

        wrap(search.stable_search, 'trajectory', 0, lambda *args, **kw: True)
        wrap(search.joint, 'dispatch', 1, lambda p, *args, **kw: not p.free_assignment)
        wrap(search.v11_pairs, 'polish', 2, lambda *args, **kw: True)
        yield


def test_job(j, arm, lane, delay):
    log = []
    with inject(delay, log):
        raw = run.task(j, arm, lane)
    return dict(raw, pauses=log)


def experiment(root):
    cfg = settings()
    root.mkdir(parents=True, exist_ok=False)
    caps.save(root/'plan.json', cfg)
    for mode in MODES:
        for a in run.ARMS:
            (root/mode/a/'routes').mkdir(parents=True)
    threads()
    ctx = run.mp.get_context('spawn')
    barrier = ctx.Barrier(2)
    with ExitStack() as stack:
        pools = [stack.enter_context(ProcessPoolExecutor(1, mp_context=ctx, initializer=run.initialise,
                                                        initargs=(barrier,))) for _ in range(2)]
        for a, mode, delay, jobs in order(cfg):
            futures = [p.submit(test_job, j, a, lane, delay) for lane, (p, j) in enumerate(zip(pools, jobs))]
            batch = [f.result() for f in futures]
            for j, raw in zip(jobs, batch):
                caps.save(route(root/mode, a, j), raw)
            print(a, mode, jobs[0]['case'], jobs[0]['cap'], [(round(t['wall'], 2), t['cutoff']) for t in batch],
                  flush=True)


def replay(root, check=False):
    cfg = settings()
    require(read(root/'plan.json') == cfg and len(list(root.glob('*/*/routes/*.json'))) == 72, root)
    results, by = [], {}
    for a, mode, delay, jobs in order(cfg):
        batch = []
        for lane, j in enumerate(jobs):
            raw = read(route(root/mode, a, j))
            row, freight = audit.examine(problem(j), j, a, raw, cfg, {})
            log = raw['pauses']
            names = ['trajectory', 'dispatch', 'polish']
            indices = [names.index(t['stage']) for t in log]
            require(raw['lane'] == lane and indices == sorted(set(indices))
                    and (raw['cutoff'] or len(log) == 3) and
                    all(t['elapsed']+.001 >= t['requested'] == delay*FRACTIONS[i]
                        for i, t in zip(indices, log)), j['key'])
            waited = sum(t['elapsed'] for t in log)
            require(waited <= row['wall'] and row['cpu']+waited <= row['wall']+.025, j['key'])
            row.update(mode=mode, requested=delay, paused=waited,
                       first_id=freight['final_id'] if freight else None)
            results.append(row)
            by[mode, a, j['key']] = row
            batch.append(row)
        left, right = sorted(batch, key=lambda r: r['policy'])
        require(left['pid'] != right['pid'] and min(t['end'] for t in batch) > max(t['start'] for t in batch), a)
        for t in batch:
            t.update(spread=abs(left['start']-right['start']), joint_vs_control=outcome(left['cost']-right['cost']))
    for t in results:
        normal = by['normal', t['arm'], t['key']]
        for field in ('start_id', 'work_id', 'final_id', 'first_id', 'candidates_id'):
            t['same_'+field] = int(t[field] == normal[field])
        t['extra_cost'] = t['cost']-normal['cost']
    summary = {}
    for mode in MODES:
        data = [t for t in results if t['mode'] == mode]
        summary[mode] = dict(seconds=timings([t['wall'] for t in data]), cutoff=sum(t['cutoff'] for t in data),
                late=sum(t['late'] for t in data), excess=sum(t['excess'] for t in data),
                skew=max(t['spread'] for t in data), pairs_same=sum(
                    by[mode, 'reverse', t['key']]['final_id'] == t['final_id'] for t in data if t['arm'] == 'forward'),
                outcomes=dict(Counter(t['joint_vs_control'] for t in data if t['policy'] == 'joint')),
                **{k: sum(t[k] for t in data) for k in data[0] if k.startswith('same_')})
    seal(root, {'runs.csv': csv(results), 'summary.json': json_bytes(summary)},
         ('v12_pressure', 'audit_v12', 'audit_v11', 'audit_routes'), check)
    print(summary, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not args.check:
        experiment(args.root)
    replay(args.root, args.check)
