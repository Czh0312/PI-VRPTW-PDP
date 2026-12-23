"""Fresh, matched starts for all three M6 policies, with no shared assignments."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
import multiprocessing as mp
import os
from pathlib import Path
from time import perf_counter, sleep

import psutil

from . import compare_collection, panel_acceptance, phase5, v12_search
from .gap_panel import ARCHIVE, caps, problem, read, require, route, sha, source, threads
from .phase8_pilot import source_hashes
from .run_acceptance import GATES

ARMS = ('forward', 'reverse')
ORDER = phase5.POLICIES
SOURCES = ('run_v12', 'v12_search', 'v11_search', 'v11_pairs', 'v11_proposal', 'panel_search',
           'panel_acceptance', 'cache_retained', 'retained_search', 'stable_freight', 'van_dispatch',
           'van_queue', 'van_screen', 'locked_repair', 'repair_search', 'route_search', 'stable_seed',
           'stable_search', 'gap_search', 'wave_candidates', 'acceptance_search', 'wash_schedule',
           'recovery_seed', 'return_waves', 'turnover_search', 'dispatch_v2', 'gap_panel', 'strict_experiment')
_BARRIER = None


def settings():
    path = ARCHIVE/'panel.json'
    require(sha(path) == compare_collection.LOCKS['panel.json'], 'Changed panel')
    cfg = read(path)
    grouped = {}
    for j in cfg['tasks']:
        require(j['policy'] in ORDER and j['seconds'] == 6 and j['seed'] == 42 and
                j['model'] == 6 and 1 <= int(j['case'][-2:]) <= 7, j['key'])
        grouped.setdefault(j['key'].rsplit('_', 1)[0], {})[j['policy']] = j
    require(len(cfg['tasks']) == 3780 and len(grouped) == 1260, 'Coverage')
    for key, group in grouped.items():
        for name in ORDER:
            require(group[name] == dict(group['joint'], policy=name, key=key+'_'+name), key)
    return dict(panel=sha(path), seed=42, seconds=6., iterations=100000, freight_seconds=3.,
                freight_iterations=50000, margin=.6, arms=list(ARMS), workers=3, threads=1, epsilon=1e-6,
                tasks=[g['joint'] for g in grouped.values()], models=source_hashes(),
                sources={s: source(s) for s in SOURCES}, gates=GATES + ['complete_work', 'matched_starts'],
                start_tolerance=.100, protocol='fresh_per_cap_synchronised')


def tasks(cfg):
    for arm in ARMS:
        indexed = list(enumerate(cfg['tasks']))
        for index, job in (indexed if arm == 'forward' else reversed(indexed)):
            # Every case changes lane in the reverse pass. Each lane does all three jobs equally often.
            offset = (index + int(arm == 'reverse')) % 3
            sequence = ORDER[offset:]+ORDER[:offset]
            key = job['key'].removesuffix('_joint')
            yield arm, [dict(job, policy=name, key=key+'_'+name) for name in sequence]


def initialise(barrier):
    global _BARRIER
    _BARRIER = barrier


def task(j, arm, lane):
    p = problem(j).with_options(free_assignment=True, pool_max=j['cap'])
    with panel_acceptance.isolated():
        _BARRIER.wait(timeout=60)
        begin = perf_counter()
        result = v12_search.solve(p, j['policy'])
        end = perf_counter()
    return dict(arm=arm, lane=lane, job=j, pid=os.getpid(), begin=begin, end=end, **result)


def receipt(rec):
    return dict(key=rec['job']['key'], lane=rec['lane'], pid=rec['pid'], begin=rec['begin'], end=rec['end'],
                wall=rec['wall'], cpu=rec['cpu'], cutoff=rec['cutoff'], iterations=rec['iterations'],
                freight=rec.get('freight', {}).get('wall', 0.), cost=rec['result']['info']['objective'])


def permit(sample, slow):
    """Check admission between groups only. Never give an individual job extra time."""
    busy, ratio = sample['busy'], sample['load']/sample['cores']
    if busy is None or busy >= 60 or ratio >= 1.75:
        return False
    if slow:
        return busy < 38 and ratio < 1.35
    return ratio < 1.25 or busy < 35


def slowed(items):
    return any(t['cutoff'] or t['wall'] > 3.6 or t['freight'] > 2.1 or
               t['wall'] > max(.3, 1.6*t['cpu']) for t in items)


def admit(last, slow):
    readings, tick = [], perf_counter()
    while True:
        now = psutil.cpu_times()
        total = sum(now)-sum(last)
        busy = 100*(1-(now.idle-last.idle)/total) if total > 0 else None
        row = dict(busy=busy, load=os.getloadavg()[0], cores=os.cpu_count() or 1, elapsed=perf_counter()-tick)
        readings.append(row)
        if permit(row, slow):
            return readings, now
        last = now
        sleep(.35 if row['elapsed'] < 60 else 2.)


def path_for(root, index):
    return root/'dispatch'/f'{index:04}.json'


def run(root, cfg, resume=False):
    if not resume:
        root.mkdir(parents=True, exist_ok=False)
        (root/'dispatch').mkdir()
        caps.save(root/'plan.json', cfg)
        for arm in ARMS:
            (root/arm/'routes').mkdir(parents=True)
    require(cfg == read(root/'plan.json'), 'Protocol drift')
    done = sorted((root/'dispatch').glob('*.json'))
    queue = list(tasks(cfg))
    slow = False
    for i, path in enumerate(done):
        arm, group = queue[i]
        wave = read(path)
        require(path == path_for(root, i) and wave['arm'] == arm and wave['slow'] == slow, path)
        for j, t in zip(group, wave['results'], strict=True):
            require(j['key'] == t['key'] and sha(route(root, arm, j)) == t['sha256'], path)
        slow = slowed(wave['results'])
    require(len(list(root.glob('*/routes/*.json'))) == 3*len(done), 'Uncommitted batch on disk')
    threads()
    ctx = mp.get_context('spawn')
    barrier = ctx.Barrier(3)
    with ExitStack() as stack:
        pools = [stack.enter_context(ProcessPoolExecutor(1, mp_context=ctx, initializer=initialise,
                                                        initargs=(barrier,))) for _ in range(3)]
        last = psutil.cpu_times()
        sleep(.25)
        for i, (arm, group) in enumerate(queue[len(done):], len(done)):
            readings, last = admit(last, slow)
            start = perf_counter()
            pending = [p.submit(task, j, arm, lane) for lane, (p, j) in enumerate(zip(pools, group))]
            batch = [f.result() for f in pending]
            elapsed = perf_counter()-start
            results = []
            for rec in batch:
                dest = route(root, arm, rec['job'])
                require(not dest.exists(), dest)
                caps.save(dest, rec)
                results.append(dict(receipt(rec), sha256=sha(dest)))
            spread = max(r['begin'] for r in results)-min(r['begin'] for r in results)
            caps.save(path_for(root, i), dict(arm=arm, slow=slow, readings=readings, spread=spread,
                                             start=start, elapsed=elapsed, load_after=os.getloadavg()[0], results=results))
            slow = slowed(results)
            if (i+1) % 35 == 0 or i+1 == len(queue) or any(t['cutoff'] for t in results) or spread > .1:
                print(i+1, arm, 'of', len(queue), 'wall', round(max(t['wall'] for t in results), 2),
                      'cuts', [t['key'] for t in results if t['cutoff']], 'skew', round(spread, 4), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, settings(), args.resume)
