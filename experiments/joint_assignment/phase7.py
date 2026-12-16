"""Packaging experiment. Pair one delivery-only solve with each reusable cap."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
from pathlib import Path
from time import perf_counter
from zipfile import ZIP_DEFLATED, ZipFile

from models.routing.model_1.alns import solve_alns as paper_fixed
from models.routing.model_2.alns import solve_alns as paper_free
from models.routing.model_3.alns import solve_alns as cycle_fixed
from models.routing.model_4.alns import solve_alns as cycle_free
from tools.data.build_current_benchmark import digest, read, write
from .common import DATA, PROFILE, check_profile, problems, replay
from .phase5 import CAPS, ITERATIONS, SECONDS, paths, schedule
from .phase6 import REFERENCE, SEEDS, SIZES, caps

PHASE6 = REFERENCE.with_name('m6_phase6_20261216')
BATCH = {1: paper_fixed, 2: paper_free, 3: cycle_fixed, 4: cycle_free}


def limits(size):
    return sorted((*CAPS, *caps(size, 'stock')), reverse=True)


def tight_caps(size):
    # At seven orders 45, 35 and 30 percent round to a cap already tested.
    return (40, 25) if size == 7 else (45, 40, 35, 30, 25)


def pool(size, pct):
    return (size*pct + 99)//100


def settings():
    check_profile()
    sources = {}
    for folder in (REFERENCE, PHASE6):
        value = digest(folder / 'solutions.zip')
        if value != read(folder / 'checks.json')['sha256']['solutions.zip']:
            raise ValueError('Unverified M6 reference')
        sources[folder.name] = value
    return dict(sources=sources, design=digest(DATA/'design.json'), profile=PROFILE.hash, seeds=list(SEEDS),
                seconds=SECONDS, iterations=ITERATIONS, caps={str(n): limits(n) for n in SIZES})


def jobs():
    for i, seed in enumerate(SEEDS):
        for j, n in enumerate(SIZES):
            kinds = [(m, 100) for m in BATCH] + [(6, k) for k in caps(n, 'stock')]
            for t in range(len(kinds)):
                for h, path in enumerate(paths(n)):
                    m, pct = kinds[(i+j+h+t) % len(kinds)]
                    yield f'{path.stem}/{seed}_M{m}_{pct}.json', (path, seed, m, pct)


def tight_jobs():
    for i, seed in enumerate(SEEDS):
        for j, n in enumerate(SIZES):
            for t, pct in enumerate(tight_caps(n)):
                for h, path in enumerate(paths(n)):
                    policies = ('joint', 'fixed')
                    for policy in (policies if (i+j+t+h) % 2 else policies[::-1]):
                        yield f'{path.stem}/{seed}_{policy}_{pct}.json', (path, seed, 6, pct, policy)


def inputs(path, seed, model, pct):
    return dict(case=path.stem, sha256=digest(path), profile=PROFILE.hash, seed=seed, model=model,
                pct=pct, seconds=SECONDS, iterations=ITERATIONS)


def trial(path, seed, model, pct, policy='fixed'):
    p = problems(path)[model]
    if model == 6:
        target = p.with_options(free_assignment=True, pool_max=pool(p.total, pct))
        entry = schedule(target, policy, seed, SECONDS)
    else:
        start = perf_counter()
        r = BATCH[model](p, max_time=SECONDS, max_iterations=ITERATIONS, seed=seed)
        entry = dict(wall=perf_counter()-start, result=r)
        if r['info']['objective'] is not None:
            replay(p, r)
        r.pop('audit', None)
    return dict(**inputs(path, seed, model, pct), entry=entry)


def run(folder, workers, resume=False, tight=False):
    config = dict(settings(), workers=workers)
    if tight:
        config['caps'] = {str(n): list(tight_caps(n)) for n in SIZES}
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder/('tight.zip' if tight else 'solutions.zip')
    params = folder/('tight_settings.json' if tight else 'settings.json')
    if resume:
        if read(params) != config:
            raise ValueError('Configuration changed')
        with ZipFile(archive) as z:
            done = set(z.namelist())
    else:
        with ZipFile(archive, 'x'):
            pass
        write(params, config)
        done = set()
    with ProcessPoolExecutor(max_workers=workers) as executor:
        tasks = {executor.submit(trial, *args): key for key, args in (tight_jobs() if tight else jobs())
                 if key not in done}
        for i, task in enumerate(as_completed(tasks), 1+len(done)):
            record = task.result()
            with ZipFile(archive, 'a', compression=ZIP_DEFLATED) as z:
                z.writestr(tasks[task], json.dumps(record, allow_nan=False))
            info = record['entry']['result']['info']
            if i % 10 == 0 or info.get('objective') is None:
                print(i, tasks[task], info['status'], info.get('objective'), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--tight', action='store_true')
    args = parser.parse_args()
    run(args.folder, args.workers, args.resume, args.tight)
