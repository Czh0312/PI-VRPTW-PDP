"""Paired nearest, transport-first and joint M6 policies under one end-to-end budget."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
from pathlib import Path
from time import perf_counter, process_time
from zipfile import ZIP_DEFLATED, ZipFile

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.alns.supply import supply_seed
from tools.data.build_current_benchmark import digest, write
from .common import DATA, PROFILE, check_profile, problems
from .phase4 import SEEDS as PREVIOUS_SEEDS, SIZES, check
from .small import no_reissue_ledger

POLICIES = ('fixed', 'sequential', 'joint')
CAPS = (100, 80, 60)
SEEDS = (*PREVIOUS_SEEDS, 23, 71)
SECONDS = 6.
ITERATIONS = 100000


def paths(size):
    return sorted((DATA / SIZES[size]).glob('CS*.csv'))


def scenario(path):
    p = problems(path)[6].with_options(free_assignment=True)
    if p.objective_mode != 'total_cost' or p.restricted_trip_domain or any(
            p.distance(o.satellite, o.customer) > min(p.distance(s, o.customer) for s in p.satellites) + 1e-8
            for o in p.orders):
        raise ValueError(f'Expected unrestricted nearest-warehouse input: {path}')
    return p


def transport_first(p, seed, seconds, fraction=.5):
    # Q unused boxes suffice for any timetable. The transport objective
    # ignores stock cost and the separate ledger quarantines clean returns.
    q = p.with_options(pool_max=p.total, objective='transport')
    started, cpu = perf_counter(), process_time()
    r = solve_alns(q, seed=seed, max_time=seconds*fraction, max_iterations=ITERATIONS//2)
    wall, used = perf_counter()-started, process_time()-cpu
    check(q, r)
    if not r['feasible']:
        raise RuntimeError('No first-stage assignment was available')
    r.pop('audit', None)
    return dict(result=r, wall=wall, cpu=used, no_reissue=no_reissue_ledger(q, r))


def schedule(p, policy, seed, seconds, first=None):
    if policy not in POLICIES or (policy == 'sequential') != (first is not None):
        raise ValueError('Unexpected policy or first stage')
    charge = first['wall'] if first else 0.
    prior = first['result'] if first else None
    left = ITERATIONS - (prior['info']['iterations'] if prior else 0)
    started, cpu = perf_counter(), process_time()
    warm = source = None
    count = 0
    q = p
    if policy != 'joint':
        selection = prior['assignment'] if prior else input_assignment(p)
        q = p.assigned(selection)
        # Reuse only a feasible plan from this policy's paid first stage.
        if prior and prior['container_pool_size'] <= p.pool_max:
            a = audit_solution(q, prior)
            if not a['valid']:
                raise ValueError(a['errors'])
            warm, source, cost = prior, 'transport', a['objective']
        candidate, count = supply_seed(q, started + min(2., .22 * (seconds-charge)))
        if candidate:
            assignment, plan = candidate
            if assignment != selection:
                raise ValueError('Locked supply seed changed a customer assignment')
            if warm is None or plan['audit']['objective'] < cost:
                warm, source = plan, 'supply'
    remaining = seconds - charge - (perf_counter()-started)
    if remaining <= 0:
        raise RuntimeError('No budget left for scheduling')
    r = solve_alns(q, seed=seed, max_time=remaining, max_iterations=left, initial_result=warm)
    wall, used = perf_counter()-started, process_time()-cpu
    if policy != 'joint':
        r['assignment'] = selection
    check(q, r)
    r.pop('audit', None)
    return dict(result=r, policy=policy, wall=wall+charge, cpu=used+(first['cpu'] if first else 0.),
                first_seconds=charge, solver_seconds=remaining, iteration_limit=left,
                locked_seed=source, locked_evaluations=count)


def block(path, seed, seconds, index):
    """The same transport decision is charged in full to every cap for this seed."""
    p = scenario(path)
    first = transport_first(p, seed, seconds)
    runs = {}
    for j in range(len(CAPS)):
        pct = CAPS[(j+index) % len(CAPS)]
        target = p.with_options(pool_max=(p.total*pct+99)//100)
        group = {}
        for i in range(len(POLICIES)):
            method = POLICIES[(i+index+2*j) % len(POLICIES)]
            group[method] = schedule(target, method, seed, seconds, first if method == 'sequential' else None)
        runs[str(pct)] = group
    return dict(case=path.stem, sha256=digest(path), profile=PROFILE.hash, size=p.total,
                seconds=seconds, seed=seed, first=first, runs=runs)


def run(folder, workers):
    check_profile()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / 'solutions.zip'
    with ZipFile(target, 'x'):
        pass
    write(folder / 'settings.json', dict(seconds=SECONDS, iterations=ITERATIONS, policies=POLICIES,
                                          seeds=SEEDS, caps=CAPS, workers=workers, profile=PROFILE.hash,
                                          design=digest(DATA / 'design.json')))
    # Keep each paired block serial on one worker. Only the parent writes archives.
    with ProcessPoolExecutor(max_workers=workers) as executor:
        tasks = [executor.submit(block, path, seed, SECONDS, i+j+k)
                 for k, seed in enumerate(SEEDS) for i, size in enumerate(SIZES) for j, path in enumerate(paths(size))]
        for number, task in enumerate(as_completed(tasks), 1):
            item = task.result()
            with ZipFile(target, 'a', compression=ZIP_DEFLATED) as z:
                z.writestr(f"{item['case']}_{item['seed']}.json", json.dumps(item, allow_nan=False))
            values = [[round(g[k]['result']['info'].get('objective', -1), 3) for k in POLICIES]
                      for g in (item['runs'][str(pct)] for pct in CAPS)]
            print(number, item['case'], item['seed'], values, flush=True)


def sensitivity(folder):
    """A separate 50-order run, changing only the transport time allocation."""
    check_profile()
    with ZipFile(folder / 'sensitivity.zip', 'x', compression=ZIP_DEFLATED) as z:
        for seed in SEEDS:
            for path in paths(50):
                p = scenario(path)
                first = transport_first(p, seed, SECONDS, .75)
                runs = {str(pct): schedule(p.with_options(pool_max=50*pct//100), 'sequential', seed,
                                          SECONDS, first) for pct in CAPS}
                item = dict(case=path.stem, sha256=digest(path), profile=PROFILE.hash, size=p.total,
                            seconds=SECONDS, seed=seed, first=first, fraction=.75, runs=runs)
                z.writestr(f'{path.stem}_{seed}.json', json.dumps(item, allow_nan=False))
                print(path.stem, seed, first['result']['info']['supply_evaluations'],
                      [round(a['result']['info'].get('objective', -1), 3) for a in runs.values()], flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--sensitivity', action='store_true', help='Additional 75/25 time split on all 50-order cases')
    args = parser.parse_args()
    if args.sensitivity:
        sensitivity(args.folder)
    else:
        run(args.folder, args.workers)
