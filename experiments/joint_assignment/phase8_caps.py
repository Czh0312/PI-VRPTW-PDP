"""Frozen development plan for release/capacity regressions and four pool caps."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import os
from pathlib import Path
import platform
from time import perf_counter, process_time

from models.routing.model_6.alns import solve_alns
from tools.data.build_jakarta_v2 import digest, json_bytes, rows
from . import phase5
from .phase8_pilot import RELEASE, SECONDS, source_hashes
from .phase8_scenarios import PAIRS, PROFILE, SEED, load, require, sha
from .small import no_reissue_ledger

SCOPES = ('waves', 'stress', 'tight', 'volume', 'weight', 'medium', 'mixed', 'base')
RATIOS = (100, 80, 60, 50)


def caps(total):
    """One solve per distinct integer cap, retaining all nominal labels."""
    values = {}
    for ratio in RATIOS:
        values.setdefault((total*ratio + 99)//100, []).append(ratio)
    return values


def plan(workers):
    require(workers > 0 and sha(PAIRS / 'checksums.json') == RELEASE, 'Unknown panel')
    hashes = json.loads((PAIRS / 'checksums.json').read_bytes())
    index = PAIRS / 'case_index.csv'
    require(sha(index) == hashes[index.name], 'Index differs')
    tasks, checked = [], set()
    panel = rows(index)
    for scenario in SCOPES:
        for row in panel:
            case = row['case']
            if row['scenario'] != scenario or (scenario != 'base' and not case.endswith('R01')):
                continue
            require(row['split'] == 'development' and 1 <= int(case[-2:]) <= 7, case)
            path = PAIRS / row['file']
            for f in (path, path.with_name('config.json'), path.parents[1] / 'economic.json'):
                if f not in checked:
                    require(sha(f) == hashes[f.relative_to(PAIRS).as_posix()], f)
                    checked.add(f)
            require(row['sha256'] == hashes[row['file']], path)
            b = int(row['boxes'])
            for cap, labels in caps(b).items():
                for policy in phase5.POLICIES:
                    key = f'{scenario}_{case}_{cap}_{policy}'
                    tasks.append(dict(key=key, case=case, scenario=scenario, orders=int(row['orders']),
                                      file=row['file'], sha256=row['sha256'], policy=policy, boxes=b,
                                      cap=cap, labels=labels, seed=SEED, seconds=SECONDS,
                                      batch='pilot' if cap == b and case.endswith('R01') else 'caps'))
    n = len({(t['case'], t['scenario']) for t in tasks})
    require(n == 210 and len({t['key'] for t in tasks}) == len(tasks), 'Unexpected task count')
    source = source_hashes()
    source['experiments/joint_assignment/phase8_caps.py'] = digest(Path(__file__).read_text(encoding='utf8').encode())
    serial = SECONDS*len(tasks)
    saved = (len(tasks)//len(phase5.POLICIES) - n)*SECONDS/2
    return dict(release=RELEASE, profile=PROFILE, source=source, seed=SEED, workers=workers,
                platform=platform.system(), python=platform.python_version(), threads_per_worker=1,
                seconds=SECONDS, iterations=phase5.ITERATIONS, ratios=list(RATIOS), inputs=n,
                serial_seconds=serial, serial_reusing_transport_seconds=serial-saved,
                transport='one unlimited-pool transport decision per case and scenario, charged at every cap',
                tasks=tasks)


def first_path(folder, job):
    return folder / 'transport' / (job['scenario'] + '_' + job['case'] + '.json')


def save(path, record):
    temp = path.with_suffix('.tmp')
    temp.write_bytes(json_bytes(record))
    temp.replace(path)


def transport(p, job, folder):
    """The same first stage is paid for in full on each locked-policy run."""
    first = first_path(folder, job)
    if not first.exists():
        require(job['cap'] == job['boxes'], 'Complete the full-pool wave first')
        q = p.with_options(pool_max=p.total, objective='transport', free_assignment=True)
        start, cpu = perf_counter(), process_time()
        r = solve_alns(q, max_time=SECONDS/2, max_iterations=phase5.ITERATIONS//2, seed=SEED)
        elapsed, work = perf_counter()-start, process_time()-cpu
        phase5.check(q, r)
        r.pop('audit', None)
        ledger = no_reissue_ledger(q, r) if r['feasible'] else None
        save(first, dict(sha256=job['sha256'], seed=SEED, result=r, wall=elapsed, cpu=work, no_reissue=ledger))
    data = json.loads(first.read_bytes())
    require(data['sha256'] == job['sha256'] and data['seed'] == SEED, job['key'])
    return data


def worker(job, folder):
    try:
        p = load(PAIRS / job['file']).with_options(free_assignment=True, pool_max=job['cap'])
        require(p.total == job['boxes'] and p.order_count == job['orders'] and p.cost_profile.hash == PROFILE
                and p.objective_mode == 'total_cost' and not p.restricted_trip_domain, job['key'])
        first = transport(p, job, folder) if job['policy'] == 'sequential' else None
        if first and not first['result']['feasible']:
            record = dict(result=None, reason='no_transport_assignment', wall=first['wall'])
            status = 'NO_SOLUTION_FOUND'
        else:
            record = phase5.schedule(p, job['policy'], SEED, SECONDS, first)
            info = record['result']['info']
            require(info['objective_mode'] == 'total_cost' and info['pool_max'] == job['cap'], job['key'])
            status = info['status']
        if first:
            record['first_sha256'] = sha(first_path(folder, job))
    except Exception as exc:
        record, status = dict(error=f'{type(exc).__name__}: {exc}'), 'ERROR'
    save(folder / 'routes' / (job['key']+'.json'), dict(job=job, **record))
    return status


def run(folder, workers, resume, stage):
    manifest = plan(workers)
    if resume:
        require(json.loads((folder/'plan.json').read_bytes()) == manifest, 'Plan changed, use a new output path')
    else:
        require(stage != 'caps', 'Run pilot first')
        folder.mkdir(parents=True, exist_ok=False)
        (folder/'transport').mkdir()
        (folder/'routes').mkdir()
        save(folder/'plan.json', manifest)
    jobs = manifest['tasks']
    if stage == 'caps':
        require(all((folder/'routes'/(j['key']+'.json')).exists() for j in jobs if j['batch']=='pilot'),
                'Complete pilot before running caps')
    print(len(jobs), 'jobs, charged', manifest['serial_seconds'], 's, estimated serial',
          manifest['serial_reusing_transport_seconds'], 's, workers', workers, flush=True)
    for name in ('OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'OMP_NUM_THREADS'):
        os.environ[name] = '1'
    with ProcessPoolExecutor(max_workers=workers) as pool:
        batches = ('pilot', 'caps') if stage == 'all' else (stage,)
        for batch in batches:
            # Finish all transport stages before their dependent cases. Never
            # pass a scheduling solution between strategies or pool caps.
            for ratio in RATIOS:
                pending = [j for j in jobs if j['batch'] == batch and j['labels'][0] == ratio
                           and not (folder/'routes'/(j['key']+'.json')).exists()]
                if not pending:
                    continue
                print(batch, ratio, 'pending', len(pending), flush=True)
                counts = Counter()
                futures = [pool.submit(worker, job, folder) for job in pending]
                for i, task in enumerate(as_completed(futures), 1):
                    counts[task.result()] += 1
                    if i % 45 == 0 or i == len(futures):
                        print(batch, ratio, i, dict(counts), flush=True)
                require(not counts['ERROR'], 'Recorded errors in batch. Inspect route records.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--stage', choices=('pilot','caps','all'), default='all')
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.folder, args.workers, args.resume, args.stage)
