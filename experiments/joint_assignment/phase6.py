"""One-factor M6 sensitivity and an availability-by-stock comparison."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from models.common.domain.instance import ProblemInstance
from models.common.no_batch import NoBatchInstance
from tools.configuration.loader import PROJECT_ROOT
from tools.data.build_current_benchmark import digest, read, write
from .common import DATA, K1, K2, PROFILE, check_profile
from .phase4 import SEEDS, SIZES
from .phase5 import CAPS, ITERATIONS, SECONDS, paths, scenario, schedule, transport_first
from .verify_phase5 import load_block

REFERENCE = PROJECT_ROOT / 'output/experiments/m6_phase5_20261216'
POLICIES = ('sequential', 'joint')
WASHES = {'wash0': 0, 'wash30': 30, 'wash60': 60}
RATIOS = {'ratio1': 1, 'ratio2': 2, 'ratio5': 5}
LEVELS = ('stock', 'away', *WASHES, *RATIOS)


def caps(size, level):
    if level == 'stock':
        # 90% and 70% round to existing limits on seven orders.
        return (50,) if size == 7 else (90, 70, 50)
    if level == 'away':
        return CAPS
    return (60,)


def variant(p, level):
    if level in ('stock', 'repeat'):
        return p
    if level in RATIOS:
        return p.with_options(e1_distance_cost=K2*RATIOS[level])
    network, orders, policy = p.network, p.orders, p.operating_policy
    if level in WASHES:
        policy = replace(policy, cleaning_duration=policy.ticks(WASHES[level]))
    elif level == 'away':
        removed = [s for s in p.satellites if p.distance(p.depot, s) == p.distance(s, p.depot) == 0]
        if len(removed) != 1:
            raise ValueError('Expected one colocated satellite')
        sites = tuple(s for s in p.satellites if s not in removed)
        nodes = {k: deepcopy(v) for k, v in network.nodes.items() if k not in removed}
        home = {o.customer: min(sites, key=lambda s: (p.distance(s, o.customer), s)) for o in orders}
        for c, s in home.items():
            nodes[c].assigned_sat = s
        orders = [replace(o, satellite=home[o.customer]) for o in orders]
        network = ProblemInstance(nodes, read(DATA/'design.json')['fleet'], speed=network.speed,
                                  distance_matrix={i: {j: p.distance(i, j) for j in nodes} for i in nodes},
                                  travel_time_matrix={i: {j: network.travel_time(i, j) for j in nodes} for i in nodes})
    else:
        raise ValueError(f'Unknown factor: {level}')
    return NoBatchInstance(network, orders, policy, p.options, economic_config=p.cost_profile.config)


def metadata(path, p, seed, level):
    return dict(case=path.stem, sha256=digest(path), size=p.total, seed=seed, level=level, seconds=SECONDS,
                sites=list(p.satellites), profile=p.cost_profile.hash, rates=p.distance_cost,
                wash_seconds=p.operating_policy.cleaning_duration)


def trial(path, level, seed, index):
    p = variant(scenario(path), level)
    if level == 'stock':
        # The first step never sees the target cap. Charge its full time
        # and iterations again, exactly as for the three archived caps.
        with ZipFile(REFERENCE/'solutions.zip') as z:
            first = load_block(z, path, p, seed)['first']
    else:
        first = transport_first(p, seed, SECONDS)
    runs = {}
    values = caps(p.total, level)
    for j in range(len(values)):
        pct = values[(index+j) % len(values)]
        q = p.with_options(pool_max=(p.total*pct+99)//100)
        order = POLICIES if (index+j) % 2 else POLICIES[::-1]
        runs[str(pct)] = {method: schedule(q, method, seed, SECONDS, first if method == 'sequential' else None)
                          for method in order}
    return dict(**metadata(path, p, seed, level), first=first, runs=runs)


def settings():
    check_profile()
    parent = digest(REFERENCE/'solutions.zip')
    if parent != read(REFERENCE/'checks.json')['sha256']['solutions.zip']:
        raise ValueError('Changed phase five reference')
    return dict(reference_sha256=parent, profile=PROFILE.hash, design=digest(DATA/'design.json'),
                seeds=list(SEEDS), policies=list(POLICIES), seconds=SECONDS, iterations=ITERATIONS,
                cleaning_minutes=WASHES, ratios=RATIOS, base_ratio=K1/K2,
                cap_pct={str(n): {k: list(caps(n, k)) for k in LEVELS} for n in SIZES})


def jobs():
    for i, seed in enumerate(SEEDS):
        for j, level in enumerate(LEVELS):
            for k, size in enumerate(SIZES):
                for h, path in enumerate(paths(size)):
                    key = f'{level}/{path.stem}_{seed}.json'
                    yield key, (path, level, seed, i+j+k+h)


def run(folder, workers, resume=False):
    folder.mkdir(parents=True, exist_ok=True)
    config = dict(settings(), workers=workers)
    archive = folder/'solutions.zip'
    if resume:
        if read(folder/'settings.json') != config:
            raise ValueError('Cannot resume with different settings')
        with ZipFile(archive) as z:
            done = set(z.namelist())
    else:
        with ZipFile(archive, 'x'):
            pass
        write(folder/'settings.json', config)
        done = set()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        tasks = {pool.submit(trial, *args): name for name, args in jobs() if name not in done}
        for n, task in enumerate(as_completed(tasks), 1+len(done)):
            item = task.result()
            with ZipFile(archive, 'a', compression=ZIP_DEFLATED) as z:
                z.writestr(tasks[task], json.dumps(item, allow_nan=False))
            if n % 10 == 0 or any(not e['result']['feasible'] for g in item['runs'].values() for e in g.values()):
                print(n, tasks[task], {k: [round(g[m]['result']['info'].get('objective', -1), 3)
                                          for m in POLICIES] for k, g in item['runs'].items()}, flush=True)


def repeat_reference(folder):
    """Repeat the archived 60% comparisons to gauge wall-clock variability."""
    config = read(folder/'settings.json')
    if config != dict(settings(), workers=config['workers']):
        raise ValueError('Reference mismatch')
    with ZipFile(folder/'repeat.zip', 'x', compression=ZIP_DEFLATED) as z:
        for i, seed in enumerate(SEEDS):
            for j, size in enumerate(SIZES):
                for h, path in enumerate(paths(size)):
                    item = trial(path, 'repeat', seed, i+j+h)
                    z.writestr(f'{path.stem}_{seed}.json', json.dumps(item, allow_nan=False))
                print('repeated', size, seed, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--repeat', action='store_true', help='Repeat the unchanged 60% reference separately')
    args = parser.parse_args()
    if args.repeat:
        repeat_reference(args.folder)
    else:
        run(args.folder, args.workers, args.resume)
