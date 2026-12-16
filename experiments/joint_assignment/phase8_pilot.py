"""Paired R01 development pilot. Each job has a separate clock and durable result."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import os
from pathlib import Path
import platform
from time import perf_counter, process_time

from models.routing.model_1.alns import solve_alns as fixed_paper
from models.routing.model_2.alns import solve_alns as free_paper
from models.routing.model_6.alns import solve_alns
from tools.configuration.loader import PROJECT_ROOT
from tools.data.build_jakarta_v2 import json_bytes, rows, digest
from . import phase5
from .phase8_scenarios import PAIRS, PROFILE, SCENARIOS, SEED, load, require, sha

RELEASE = 'ae270c760cec7c2e1e49ff066a4a9631305ffe795f1cbc4167599ddeea5b58c9'
PAPER = {'M1': fixed_paper, 'M2': free_paper}
SECONDS = 6.


def jobs():
    require(sha(PAIRS / 'checksums.json') == RELEASE, 'Unknown pair release')
    hashes = json.loads((PAIRS / 'checksums.json').read_bytes())
    require(sha(PAIRS / 'case_index.csv') == hashes['case_index.csv'], 'Changed case index')
    selected = [r for r in rows(PAIRS / 'case_index.csv') if r['case'].endswith('_R01')]
    for scenario in SCENARIOS:
        group = [r for r in selected if r['scenario'] == scenario]
        require(len(group) == 15, scenario)
        methods = list(phase5.POLICIES)
        if scenario in ('base', 'hours', 'mixed'):
            methods.extend(PAPER)
        for r in group:
            path = PAIRS / r['file']
            for file in (path, path.with_name('config.json'), path.parents[1] / 'economic.json'):
                require(sha(file) == hashes[file.relative_to(PAIRS).as_posix()], file)
            require(r['split'] == 'development' and r['sha256'] == hashes[r['file']], path)
            for method in methods:
                yield dict(case=r['case'], scenario=scenario, policy=method, file=r['file'],
                           table_sha256=r['sha256'], seed=SEED, seconds=SECONDS,
                           key=f"{scenario}_{r['case']}_{method}")


def source_hashes():
    paths = [Path(__file__), Path(phase5.__file__), Path(__file__).with_name('phase8_scenarios.py'),
             Path(__file__).with_name('small.py'), PROJECT_ROOT / 'tools/configuration/benchmark.py',
             PROJECT_ROOT / 'tools/configuration/loader.py']
    for name in ('common', 'routing/alns', 'routing/model_1', 'routing/model_2', 'routing/model_6'):
        paths.extend((PROJECT_ROOT / 'models' / name).rglob('*.py'))
    return {p.relative_to(PROJECT_ROOT).as_posix(): digest(p.read_text(encoding='utf-8').encode())
            for p in sorted(set(paths))}


def compute(job):
    path, method = PAIRS / job['file'], job['policy']
    p = load(path, int(method[1]) if method in PAPER else 6)
    require(p.cost_profile.hash == PROFILE and sha(path) == job['table_sha256'], path)
    if method in PAPER:
        started = perf_counter()
        r = PAPER[method](p, max_time=SECONDS, max_iterations=phase5.ITERATIONS, seed=SEED)
        wall = perf_counter() - started
        r.pop('audit', None)
        return dict(result=r, wall=wall)
    p = p.with_options(free_assignment=True, pool_max=p.total)
    first = None
    if method == 'sequential':
        q = p.with_options(objective='transport')
        start, cpu = perf_counter(), process_time()
        r = solve_alns(q, seed=SEED, max_time=SECONDS/2, max_iterations=phase5.ITERATIONS//2)
        first = dict(result=r, wall=perf_counter()-start, cpu=process_time()-cpu)
        phase5.check(q, r)
        r.pop('audit', None)
        if not r['feasible']:
            return dict(first=first, result=None, wall=first['wall'], reason='no_transport_assignment')
    outcome = phase5.schedule(p, method, SEED, SECONDS, first)
    if first:
        outcome['first'] = first
    return outcome


def worker(job, folder):
    try:
        outcome = compute(job)
        data = json_bytes(dict(job=job, **outcome))
        status = (outcome['result'] or outcome['first']['result'])['info']['status']
    except Exception as exc:
        status = 'ERROR'
        data = json_bytes(dict(job=job, error=f'{type(exc).__name__}: {exc}'))
    dest = folder / (job['key'] + '.json')
    stage = dest.with_suffix('.tmp')
    stage.write_bytes(data)
    stage.replace(dest)
    return status


def run(folder, workers, resume=False):
    from collections import Counter
    todo = list(jobs())
    plan = dict(release=RELEASE, scope='R01_development_full_pool_pilot', workers=workers,
                seconds_serial=len(todo)*SECONDS, python=platform.python_version(),
                threads_per_worker=1, platform=platform.system(), source=source_hashes(), tasks=todo)
    if resume:
        require(json.loads((folder / 'plan.json').read_bytes()) == plan, 'Resume inputs changed')
    else:
        folder.mkdir(parents=True, exist_ok=False)
        (folder / 'plan.json').write_bytes(json_bytes(plan))
    folder = folder / 'routes'
    folder.mkdir(exist_ok=True)
    print(len(todo), 'tasks, serial budget', plan['seconds_serial'], 's', flush=True)
    for name in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS'):
        os.environ[name] = '1'
    with ProcessPoolExecutor(max_workers=workers) as pool:
        # Complete the original settings first. Resume only jobs without a completed record.
        for scenario in SCENARIOS:
            pending = [j for j in todo if j['scenario'] == scenario and not (folder / (j['key']+'.json')).exists()]
            results = [pool.submit(worker, j, folder) for j in pending]
            print(scenario, dict(Counter(f.result() for f in as_completed(results))), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.folder, args.workers, args.resume)
