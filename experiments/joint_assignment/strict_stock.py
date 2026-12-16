"""Independent small-cap feasibility probes. Never included in the timed ranking."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import os
from pathlib import Path

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.bounds import physical_bounds
from tools.data.build_jakarta_v2 import json_bytes, digest
from .phase8_cap_bounds import stock_floor
from .strict_experiment import caps, instance, plan, read, require, sha, worker
from .verify_strict import check_job, csv, output_files, trace


def probe_caps(minimum, total):
    """Distinct integer probes at the lower bound, halfway to 50%, and just below 50%."""
    half = (total+1)//2
    return sorted(n for n in {minimum, (minimum+half)//2, half-1} if minimum <= n < half)


def probe_plan(folder, workers):
    spec = read(folder/'plan.json')
    require(workers > 0 and spec == plan(folder, spec['workers']), 'Plan changed')
    jobs = []
    for j in spec['tasks']:
        if j['scenario'] != 'strict' or j['policy'] != 'fixed' or j['cap'] != j['boxes']:
            continue
        p = instance(j).with_options(free_assignment=True, pool_max=j['boxes'])
        free = stock_floor(p, physical_bounds(p))
        q = p.assigned(input_assignment(p))
        fixed = max(free, stock_floor(q, physical_bounds(q)))
        for mode, floor in [('fixed', fixed), ('joint', free)]:
            for n in probe_caps(floor, p.total):
                jobs.append(dict(j, policy=mode, lower=floor, cap=n, labels=['probe'],
                                 key=f"probe_{j['case']}_{n}_{mode}"))
    require(len({j['key'] for j in jobs}) == len(jobs) and
            len({j['case'] for j in jobs}) == 105, 'Probe coverage')
    return dict(parent_sha256=sha(folder/'plan.json'), workers=workers, threads=1,
                module=digest(Path(__file__).read_text(encoding='utf8').encode()), tasks=jobs)


def verify(dest, jobs, check):
    rows, chains, hashes = [], [], {}
    for j in jobs:
        k = j['key']
        p = instance(j)
        path = dest/'routes'/(k+'.json')
        hashes[k] = sha(path)
        row = check_job(dest, j, p, None, profile=j['profile'], e1_rate=j['e1_rate'])
        require(row['status'] != 'ERROR', k)
        row.update(pool_lb=j['lower'], assignment='')
        if row['final_replay']:
            result = read(path)['result']
            require(j['lower'] <= row['pool'] <= j['cap'], k)
            q = p.with_options(free_assignment=j['policy']=='joint', pool_max=j['cap'])
            chains.extend(trace(q, result, k))
            row['assignment'] = '|'.join(result['assignment'][o.customer] for o in p.orders)
        rows.append(row)
    counts = dict(status=Counter(r['status'] for r in rows), orders=len(chains),
                  checked=sum(r['final_replay'] for r in rows))
    output_files(dest/'audit', {'runs.csv': csv(rows), 'chains.csv': csv(chains),
                 'sources.json': json_bytes(hashes), 'checks.json': json_bytes(counts)},
                 check or (dest/'audit').exists())
    print(counts)


def run(folder, workers, resume, check):
    spec = probe_plan(folder, workers)
    dest = folder/'stock'
    if resume or check:
        require(read(dest/'plan.json') == spec, 'Different probe plan')
    else:
        (dest/'routes').mkdir(parents=True, exist_ok=False)
        caps.save(dest/'plan.json', spec)
    if not check:
        todo = [j for j in spec['tasks'] if not (dest/'routes'/(j['key']+'.json')).exists()]
        print(len(todo), 'small-cap checks', workers, 'workers', flush=True)
        for env in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS'):
            os.environ[env] = '1'
        counts = Counter()
        with ProcessPoolExecutor(max_workers=workers) as pool:
            tasks = [pool.submit(worker, dest, j) for j in todo]
            for i, f in enumerate(as_completed(tasks), 1):
                counts[f.result()] += 1
                if i%50 == 0 or i == len(tasks):
                    print(i, '/', len(tasks), dict(counts), flush=True)
    verify(dest, spec['tasks'], check)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    run(args.folder, args.workers, args.resume, args.check)
