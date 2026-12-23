"""Rerun all V10 joint jobs with local computation reuse and a three-process pool."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import gc
from pathlib import Path
from time import perf_counter, process_time, sleep

from . import cache_retained, guard_retained as guard
from .gap_panel import caps, problem, read, require, route, sha, source, threads
from .run_repair import admit


def settings():
    cfg, details = guard.settings()
    dependencies = ('gap_search', 'dispatch_v2', 'route_search', 'wave_candidates', 'acceptance_search')
    return cfg, dict(details, cache=source('cache_retained'), runner=source('run_cached'),
                     tables={n: source(n) for n in dependencies},
                     slow_ratio=1.2, slow_seconds=3.6)


def slow_after(records, details):
    return any(r['cutoff'] or r['wall'] >= details['slow_seconds']
               or r['wall'] > details['slow_ratio']*r['cpu'] for r in records)


def solve(root, arm, job):
    path = route(root, arm, job)
    require(job['policy'] == 'joint' and not path.exists(), path)
    p = problem(job).with_options(free_assignment=True, pool_max=job['cap'])
    gc.collect()
    enabled = gc.isenabled()
    gc.disable()
    try:
        start = process_time()
        rec = cache_retained.schedule(p)
        cpu = process_time() - start
    finally:
        if enabled:
            gc.enable()
    caps.save(path, dict(job=job, arm=arm, cpu=cpu, first_sha256=None, first_seconds=0., **rec))
    return dict(key=job['key'], wall=rec['wall'], cpu=cpu, cutoff=rec['cutoff'], sha256=sha(path))


def run(root, resume=False):
    cfg, details = settings()
    logs = root/'dispatch'
    if not resume:
        root.mkdir(parents=True, exist_ok=False)
        logs.mkdir()
        caps.save(root/'plan.json', cfg)
        caps.save(root/'dispatch.json', details)
        for arm in cfg['arms']:
            (root/arm/'routes').mkdir(parents=True)
    require(read(root/'plan.json') == cfg and read(root/'dispatch.json') == details, 'Changed cached protocol')
    paths = sorted(logs.glob('*.json'))
    require(not resume or (paths and read(paths[-1])['slots'] == 0), 'Only deferred batches can resume')
    todo = {a: guard.sequence(cfg, a) for a in cfg['arms']}
    for path in paths:
        log = read(path)
        jobs = todo[log['arm']]
        for r in log['results']:
            j = jobs.pop(0)
            require(j['key'] == r['key'] and sha(route(root, log['arm'], j)) == r['sha256'], path)
    index, slow = len(paths), resume
    threads()
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        for arm, jobs in todo.items():
            while jobs:
                start = perf_counter()
                if slow:
                    sleep(1.)
                decision = admit(slow)
                tick = perf_counter()
                chosen = guard.batch(jobs, decision['slots'])
                pending = [pool.submit(solve, root, arm, j) for j in chosen]
                records = [f.result() for f in pending]
                row = dict(decision, arm=arm, next_key=jobs[0]['key'], results=records,
                           idle=tick-start, elapsed=perf_counter()-tick, resumed=resume)
                caps.save(logs/f'{index:04}.json', row)
                if not chosen:
                    raise SystemExit('Deferred by load. Resume with --resume.')
                del jobs[:len(chosen)]
                slow, resume = slow_after(records, details), False
                index += 1
                if index % 10 == 0 or not jobs or any(r['cutoff'] for r in records):
                    print(index, arm, len(jobs), 'remaining', len(chosen), 'active',
                          round(row['elapsed'], 2), 's', 'cuts', sum(r['cutoff'] for r in records), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, args.resume)
