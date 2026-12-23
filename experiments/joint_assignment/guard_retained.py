"""Requalify all joint V10 jobs after timing interruptions, retaining the original controls.

The 80% cap is the slowest class in both scenarios. Serialize its solves, and
run the other three caps of an input together subject to normal load admission.
All jobs still call the same V10 worker, on the same clock, from a fresh problem.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import gc
from pathlib import Path
from time import perf_counter, sleep

from . import fair_panel, run_retained
from .gap_panel import caps, read, require, sha, source, threads
from .run_repair import admit

PRIMARY = run_retained.PREVIOUS.parent/'m6_joint_v10_20261217'
PROTOCOL = '93bd53ced276c59e3a876f35f2ec991cb0440283287ba2be5a7b0761763e3352'
SERIAL_CAP = 80


def settings():
    cfg, dispatch = run_retained.settings(PRIMARY)
    require(sha(PRIMARY/'dispatch.json') == PROTOCOL and read(PRIMARY/'dispatch.json') == dispatch,
            'V10 reference drift')
    return cfg, dict(dispatch, guard=source('guard_retained'), primary=PROTOCOL, serial_cap=SERIAL_CAP,
                     order='joint only, 100/60/50 then 80 per input; reverse entire list in round two')


def sequence(cfg, arm):
    jobs = [j for j in cfg['tasks'] if j['policy'] == 'joint']
    ordered = []
    for i in range(0, len(jobs), 4):
        block = jobs[i:i+4]
        require(len({fair_panel.key(j) for j in block}) == 1
                and [j['labels'][0] for j in block] == [100, 80, 60, 50], 'Panel order')
        ordered.extend(block[n] for n in (0, 2, 3, 1))
    return ordered if arm == 'forward' else ordered[::-1]


def batch(jobs, slots):
    if not slots or not jobs:
        return []
    if jobs[0]['labels'][0] == SERIAL_CAP:
        return jobs[:1]
    end = next((i for i, j in enumerate(jobs[:slots]) if j['labels'][0] == SERIAL_CAP), slots)
    return jobs[:end]


def slow_after(records):
    return any(r['cutoff'] or r['wall'] >= 4.5 or r['wall'] > 1.35*r['cpu'] for r in records)


def solve(root, arm, job):
    # Dispose of the previous job's cyclic planner caches between jobs. Keep
    # collection out of the search, but inside the reported batch duration.
    gc.collect()
    enabled = gc.isenabled()
    gc.disable()
    try:
        return run_retained.solve(root, arm, job)
    finally:
        if enabled:
            gc.enable()


def run(root, resume=False):
    cfg, dispatch = settings()
    logs = root/'dispatch'
    if not resume:
        root.mkdir(parents=True, exist_ok=False)
        logs.mkdir()
        caps.save(root/'plan.json', cfg)
        caps.save(root/'dispatch.json', dispatch)
        for arm in cfg['arms']:
            (root/arm/'routes').mkdir(parents=True)
    require(read(root/'plan.json') == cfg and read(root/'dispatch.json') == dispatch, 'Changed protocol')
    paths = sorted(logs.glob('*.json'))
    require(not resume or (paths and read(paths[-1])['slots'] == 0), 'Only deferred batches can resume')
    completed = {a: [] for a in cfg['arms']}
    for path in paths:
        log = read(path)
        completed[log['arm']].extend(r['key'] for r in log['results'])
    index = len(paths)
    slow = resume
    threads()
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        for arm in cfg['arms']:
            jobs = sequence(cfg, arm)
            offset = len(completed[arm])
            require(completed[arm] == [j['key'] for j in jobs[:offset]], arm)
            while offset < len(jobs):
                start = perf_counter()
                if slow:
                    sleep(1.)
                decision = admit(slow)
                tick = perf_counter()
                chosen = batch(jobs[offset:], decision['slots'])
                pending = [pool.submit(solve, root, arm, j) for j in chosen]
                records = [f.result() for f in pending]
                row = dict(decision, arm=arm, next_key=jobs[offset]['key'], results=records,
                           idle=tick-start, elapsed=perf_counter()-tick, resumed=resume)
                caps.save(logs/f'{index:04}.json', row)
                if not chosen:
                    raise SystemExit('Deferred by load. Resume with --resume.')
                offset += len(chosen)
                slow = slow_after(records)
                resume = False
                index += 1
                if index % 10 == 0 or offset == len(jobs) or any(r['cutoff'] for r in records):
                    print(index, arm, len(jobs)-offset, 'remaining', len(chosen), 'active',
                          round(row['elapsed'], 2), 's', 'cuts', sum(r['cutoff'] for r in records), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, args.resume)
