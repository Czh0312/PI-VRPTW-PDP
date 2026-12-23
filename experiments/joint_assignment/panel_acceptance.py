"""Complete the development matrix without rerunning the three verified slices."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
import gc
from pathlib import Path
from time import perf_counter

from . import compare_collection, nearest_refine, panel_search, run_repair
from .fair_panel import ARMS, key
from .gap_panel import ARCHIVE, caps, check_first, problem, read, require, route, sha, source, threads
from .phase8_pilot import source_hashes
from .run_acceptance import GATES

JOINT = ARCHIVE.parent/'m6_joint_v10_cached_20261218'
SEQUENTIAL = ARCHIVE.parent/'m6_freight_stable_20261218'
NEAREST = ARCHIVE.parent/'m6_nearest_refine_20261218'
CHUNK = 10
SLICES = (JOINT, SEQUENTIAL, NEAREST)


def archive(j):
    if j['orders'] == 50 and j['scenario'] in ('strict', 'mixed'):
        return {'joint': JOINT, 'sequential': SEQUENTIAL}.get(j['policy'])
    if j['policy'] == 'fixed' and j['scenario'] == 'strict' and j['orders'] == 20:
        return NEAREST
    return None


def lock(folder):
    path = folder/'evidence/files.json'
    index = read(path)
    for item in ('plan.json', 'audit/runs.csv', 'audit/pairs.csv', 'audit/stability.json'):
        require(sha(folder/item) == index[item], item)
    result = read(folder/'audit/stability.json')
    require(result['stable'] if folder == SEQUENTIAL else result['accepted'], folder)
    return sha(path)


def plan():
    require(sha(ARCHIVE/'panel.json') == compare_collection.LOCKS['panel.json'], 'Acceptance panel')
    panel = read(ARCHIVE/'panel.json')['tasks']
    prior = {f.name: lock(f) for f in SLICES}
    for folder in SLICES:
        pinned = read(folder/'plan.json')
        jobs = [t for t in panel if archive(t) == folder]
        saved = {t['key']: t for t in pinned['tasks']}
        require(all(saved[t['key']] == t for t in jobs) and pinned['workers'] == 3 and
                len(jobs) == (140 if folder == NEAREST else 280), folder)
    tasks = [t for t in panel if archive(t) is None]
    first = [t for t in tasks if t['policy']=='sequential' and t['cap']==t['boxes']]
    require(len(panel) == len({j['key'] for j in panel}) == 3780 and len(tasks) == 3080
            and len(first) == len({key(t) for t in first}) == 245
            and all(j['seconds'] == 6 and j['seed'] == 42 and j['model'] == 6 and
                    '01' <= j['case'][-2:] <= '07' for j in panel), 'Development scope')
    modules = ('panel_acceptance', 'panel_search', 'turnover_search', 'acceptance_search', 'stable_search',
               'stable_seed', 'wave_candidates', 'recovery_seed', 'dispatch_v2', 'wash_schedule', 'return_waves',
               'gap_search', 'route_search', 'strict_experiment', 'run_repair', 'fair_panel', 'gap_panel',
               'run_acceptance', 'compare_collection', 'nearest_refine')
    return dict(panel=sha(ARCHIVE/'panel.json'), previous=prior, seed=42, seconds=6, workers=3, threads=1,
                iterations=100000, alns_steps=48, finalists=4, freight_seconds=3, freight_iterations=50000,
                epsilon=1e-6, gates=GATES, arms=list(ARMS), cases=1260, first=first, tasks=tasks,
                chunk=CHUNK, models=source_hashes(), modules={n: source(n) for n in modules})


@contextmanager
def isolated():
    """Never carry a search cache or postpone cyclic garbage into the next timed job."""
    enabled = gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.enable()


def solve(root, stage, arm, j):
    p = problem(j).with_options(pool_max=j['cap'], free_assignment=True)
    extra = {}
    if stage == 'freight':
        dest = caps.first_path(root/arm, j)
        require(not dest.exists() and j['cap'] == j['boxes'] and j['policy'] == 'sequential', dest)
        with isolated():
            rec = panel_search.freight(p.with_options(objective='transport'))
        extra = dict(sha256=j['sha256'], seed=j['seed'])
    else:
        dest = route(root, arm, j)
        require(not dest.exists(), dest)
        first = None
        if j['policy'] == 'sequential':
            path = caps.first_path(root/arm, j)
            extra['first_sha256'] = sha(path)
            first = check_first(path, j, extra['first_sha256'])
            require(first['arm'] == arm and first['job']['case'] == j['case'] and
                    first['job']['scenario'] == j['scenario'], path)
        with isolated():
            rec = panel_search.schedule(p, j['policy'], first)
    caps.save(dest, dict(job=j, arm=arm, **rec, **extra))
    wall = rec['wall']-rec.get('first_seconds', 0.)
    return dict(key=j['key'], sha256=sha(dest), wall=wall, cpu=rec['cpu'], cutoff=rec['cutoff'],
                late=rec['wall'] > (3 if stage == 'freight' else j['seconds']),
                feasible=bool(rec['result']['feasible']))


def block(root, stage, arm, tasks):
    return [solve(root, stage, arm, t) for t in tasks]


def order(cfg, stage, arm):
    jobs = cfg['first'] if stage == 'freight' else cfg['tasks']
    return jobs if arm == 'forward' else jobs[::-1]


def waves(root, stage, cfg, pool):
    folder = root/stage
    folder.mkdir(exist_ok=True)
    logs = [read(f) for f in sorted(folder.glob('*.json'))]
    done = {a: [r['key'] for log in logs if log['arm']==a for r in log['results']] for a in ARMS}
    index = len(logs)
    slow = bool(logs and (not logs[-1]['slots'] or slow_after(logs[-1]['results'])))
    for arm in ARMS:
        jobs = order(cfg, stage, arm)
        require([j['key'] for j in jobs[:len(done[arm])]] == done[arm], 'Unmatched resume')
        todo = jobs[len(done[arm]):]
        while todo:
            gate = run_repair.admit(slow)
            tick = perf_counter()
            slots = gate['slots']
            batch = todo[:slots*CHUNK]
            futures = [pool.submit(block, root, stage, arm, batch[i::slots])
                       for i in range(min(slots, len(batch)))]
            results = [r for f in futures for r in f.result()]
            by = {r['key']: r for r in results}
            log = dict(gate, arm=arm, next_key=todo[0]['key'], elapsed=perf_counter()-tick,
                       idle=gate['wait'], results=[by[t['key']] for t in batch])
            caps.save(folder/f'{index:04}.json', log)
            if not slots:
                raise SystemExit('Load remains high. Continue with --resume.')
            index += 1
            slow = slow_after(results)
            del todo[:len(batch)]
            if not todo or index % 10 == 0 or any(r['late'] or r['cutoff'] or not r['feasible'] for r in results):
                print(stage, arm, len(todo), 'remaining', slots, 'slots', round(log['elapsed'], 2), 's',
                      [r['key'] for r in results if r['late'] or r['cutoff'] or not r['feasible']], flush=True)


def slow_after(results):
    return any(r['wall'] > 3.6 or r['late'] or r['cutoff'] for r in results)


def run(root, resume=False):
    cfg = plan()
    if not resume:
        root.mkdir(parents=True, exist_ok=False)
        for a in ARMS:
            (root/a/'routes').mkdir(parents=True)
            (root/a/'transport').mkdir()
        caps.save(root/'plan.json', cfg)
    require(read(root/'plan.json') == cfg, 'Changed plan')
    threads()
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        waves(root, 'freight', cfg, pool)
        waves(root, 'dispatch', cfg, pool)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, args.resume)
