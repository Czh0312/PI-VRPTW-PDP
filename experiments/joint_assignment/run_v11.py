"""Run V11 on the entire development domain affected by the new operators."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import os
from pathlib import Path
from time import perf_counter, sleep

from . import panel_acceptance, run_repair, v11_search, v11_supply
from .gap_panel import caps, problem, read, require, route, sha, source, threads

CHUNK = 6
SOURCES = ('run_v11', 'v11_search', 'v11_pairs', 'v11_proposal', 'retained_search', 'van_queue',
           'route_search', 'van_dispatch', 'van_screen', 'gap_search', 'return_waves', 'wash_schedule')


def settings():
    cfg = v11_supply.settings()
    for field in ('first', 'freight_seconds', 'freight_iterations', 'gates'):
        del cfg[field]
    cfg.update(chunk=CHUNK, search_margin=v11_search.MARGIN, retention=2,
               code={n: source(n) for n in SOURCES})
    return cfg


def solve(root, arm, j):
    path = route(root, arm, j)
    require(not path.exists() and j['policy'] == 'joint', path)
    p = problem(j).with_options(free_assignment=True, pool_max=j['cap'])
    with panel_acceptance.isolated():
        rec = v11_search.schedule(p)
    caps.save(path, dict(job=j, arm=arm, **rec))
    return dict(key=j['key'], wall=rec['wall'], cpu=rec['cpu'], cutoff=rec['cutoff'], sha256=sha(path))


def width(sample, slow):
    # A long load average can outlast a spike. Check recent CPU activity too.
    busy, ratio = sample['busy'], sample['load']/sample['cores']
    if busy is None or busy >= 70 or ratio >= 2:
        return 0
    if slow or busy >= 55 or (ratio >= 1.25 and busy >= 40):
        return 1
    return 2 if busy >= 43 or ratio >= 1.25 else 3


def admit(slow):
    readings, start = [], perf_counter()
    while True:
        sample = run_repair.pressure()
        slots = width(sample, slow)
        wait = perf_counter()-start
        readings.append(dict(sample, slots=slots, elapsed=wait))
        if slots or wait >= 60:
            return dict(readings=readings, slots=slots, wait=wait, slow=slow)
        sleep(1.)


def block(root, arm, jobs):
    return [solve(root, arm, j) for j in jobs]


def slow_after(results):
    return not results or any(t['cutoff'] or t['wall'] > 3.75 for t in results)


def order(cfg):
    jobs = cfg['tasks']
    return [(arm, j) for arm in cfg['arms'] for j in (jobs if arm == 'forward' else jobs[::-1])]


def run(root, resume=False):
    cfg = settings()
    logs = root/'dispatch'
    if not resume:
        root.mkdir(parents=True, exist_ok=False)
        logs.mkdir()
        caps.save(root/'plan.json', cfg)
        for arm in cfg['arms']:
            (root/arm/'routes').mkdir(parents=True)
    require(read(root/'plan.json') == cfg, 'Changed V11 plan')
    todo = order(cfg)
    prior = sorted(logs.glob('*.json'))
    require(not resume or (prior and not read(prior[-1])['slots']), 'Only deferred waves can resume')
    for path in prior:
        wave = read(path)
        for r in wave['results']:
            arm, j = todo.pop(0)
            require((wave['arm'], r['key']) == (arm, j['key']) and sha(route(root, arm, j)) == r['sha256'], path)
    threads()
    index, slow = len(prior), resume
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        while todo:
            gate = admit(slow)
            slots, arm = gate['slots'], todo[0][0]
            jobs = [j for a, j in todo[:slots*CHUNK] if a == arm]
            start = perf_counter()
            pending = [pool.submit(block, root, arm, jobs[i::slots]) for i in range(min(len(jobs), slots))]
            done = {t['key']: t for future in pending for t in future.result()}
            results = [done[j['key']] for j in jobs]
            record = dict(gate, arm=arm, next_key=todo[0][1]['key'], results=results, elapsed=perf_counter()-start,
                          load_after=os.getloadavg()[0])
            caps.save(logs/f'{index:04}.json', record)
            if not slots:
                raise SystemExit('Load remains high. Resume from the saved wave with --resume.')
            del todo[:len(jobs)]
            slow = slow_after(results)
            index += 1
            if slow or not todo or index % 5 == 0 or todo[0][0] != arm:
                print(index, arm, len(todo), 'left', slots, 'workers', round(record['elapsed'], 2), 's',
                      'max', round(max(t['wall'] for t in results), 3),
                      'cuts', [t['key'] for t in results if t['cutoff']], flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, args.resume)
