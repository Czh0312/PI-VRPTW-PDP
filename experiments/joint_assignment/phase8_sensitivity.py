"""Seed-42 paired wash, line-haul price and depot-colocation experiments."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
import json
from math import dist, isclose
import os
from pathlib import Path
import platform
from time import perf_counter

from models.common.cycle.single_batch_cost import SingleBatchCostInstance
from models.common.no_batch import NoBatchInstance
from tools.configuration.loader import PROJECT_ROOT
from tools.data.build_jakarta_v2 import digest, rows
from . import phase5, phase8_caps as caps
from .common import K1, K2
from .phase8_pilot import PAPER, RELEASE, SECONDS
from .phase8_scenarios import PAIRS, PROFILE, SEED, check_case, load, location, relocate, require, sha


ROOT = PROJECT_ROOT / 'output/experiments/m6_phase8_20261216'
BASE = ROOT / 'caps_final'
ARCHIVE = ROOT / 'paired/pilot'
ANCHORS = {'plan.json': 'f34f8782e26c98100253ee768977171822a453de6241a0579998f7a3cd0c9e46',
           'audit/sources.json': '94575c301e0e5234c0e182afbdeb123e7df41b416f5f3d56580730c32eb23286',
           'paper/plan.json': 'ebc47590b5f4fee510a36fdf218b0b3d2bb1ce6de8eca70efa3ab34417eaeaf9'}
WASHES = {'wash0': 0, 'wash30': 30, 'wash60': 60}
RATIOS = {'ratio1': 1, 'ratio2': 2, 'ratio5': 5}
LEVELS = ('base', 'repeat', *WASHES, *RATIOS, 'relocate')
PAPER_LEVELS = ('base', *RATIOS, 'relocate')
TIGHT = (60, 50)


def percentages(level):
    require(level in LEVELS, level)
    return caps.RATIOS if level in ('base', 'relocate') else TIGHT


def configure(p, level):
    """Load the original site table for this level before applying clock or price changes."""
    require(level in LEVELS and p.cost_profile.hash == PROFILE, level)
    rate = K2*RATIOS[level] if level in RATIOS else K1
    if level in RATIOS:
        if p.model_number == 6:
            p = p.with_options(e1_distance_cost=rate)
        else:
            config = dict(p.cost_profile.config, e1_distance_cost_per_km=rate)
            p = SingleBatchCostInstance(p.network, p.orders, p.operating_policy, config, model=p.model_number)
    if p.model_number == 6:
        if level in WASHES:
            policy = replace(p.operating_policy, cleaning_duration=p.operating_policy.ticks(WASHES[level]))
            p = NoBatchInstance(p.network, p.orders, policy, p.options, economic_config=p.cost_profile.config)
        require(p.operating_policy.cleaning_duration == 60*WASHES.get(level, 15)
                and p.distance_cost == {'e1': rate, 'e2': K2} and p.objective_mode == 'total_cost'
                and not p.restricted_trip_domain, level)
    else:
        require(p.model_number in (1, 2) and level in PAPER_LEVELS and not p.reusable, level)
    r = p.cost_profile.rates
    require((r['e1_distance_cost_per_km'], r['e2_distance_cost_per_km'], r['distance_scale_to_km'],
             r['cleaning_cost_per_return'], r['container_pool_cost_per_period'], r['single_use_package_price'])
            == (rate, K2, 1, .10, .28, 3.10), level)
    return p


def instance(job):
    path = PAIRS / job['file']
    require(sha(path) == job['sha256'], path)
    p = configure(load(path, int(job['policy'][1]) if job['policy'] in PAPER else 6), job['scenario'])
    require(p.total == job['boxes'] == len(p.orders) == job['orders'] and
            p.cost_profile.hash == job['profile'], job['key'])
    return p


def site_pair(original, moved, expected):
    """Recompute each coordinate, arc, travel time, assignment and fleet from the two tables."""
    table = rows(original)
    require(relocate(table) == expected and table == rows(moved), moved)
    p, q = load(original), load(moved)
    check_case(original, 'base', p, p.order_count)
    checked = check_case(moved, 'relocate', p, p.order_count)
    site = expected['site']
    require(vars(p.fleet) == vars(q.fleet) and p.operating_policy == q.operating_policy
            and checked['colocated_sites'] == 0 and p.distance(p.depot, site) == 0 < q.distance(q.depot, site)
            and all(replace(o, satellite=q.order_map[o.id].satellite) == q.order_map[o.id] for o in p.orders), moved)
    coords = {r['node_id']: location(r) for r in table}
    for a in coords:
        for b in coords:
            d = dist(coords[a], coords[b])
            require(isclose(q.distance(a, b), d, abs_tol=1e-8) and
                    q.travel(a, b) == q.operating_policy.ticks(q.network.travel_time(a, b))
                    and isclose(q.network.travel_time(a, b), d/q.fleet.speed, abs_tol=1e-8), (moved, a, b))
            if site not in (a, b):
                require(p.distance(a, b) == q.distance(a, b) and p.travel(a, b) == q.travel(a, b), moved)
    return dict(case=original.stem, hub=original.stem.split('_')[0], orders=p.order_count,
                site=site, x=expected['x_km'], y=expected['y_km'], between='|'.join(expected['between']),
                clearance_km=expected['clearance_km'], moved_km=q.distance(q.depot, site),
                moved_seconds=q.travel(q.depot, site), nearest_changes=checked['changed_nearest'],
                sites=len(q.satellites), trucks=q.fleet.e1_count, vans=len(q.satellites)*q.fleet.e2_per_sat_count,
                service_seconds=q.service(site))


def references():
    require(all(sha(BASE/k) == code for k, code in ANCHORS.items()), 'Changed archived controls')
    parent = json.loads((BASE/'plan.json').read_bytes())
    require(parent == caps.plan(parent['workers']), 'Different solver or data from the four-cap experiment')
    jobs = [j for j in parent['tasks'] if j['scenario']=='base' and j['case'].endswith('_R01')]
    hashes = json.loads((BASE/'audit/sources.json').read_bytes())
    for j in jobs:
        for name in ('routes/'+j['key']+'.json', 'transport/base_'+j['case']+'.json'):
            require(sha(BASE/name) == hashes[name], name)
    paper = json.loads((BASE/'paper/plan.json').read_bytes())
    controls = [j for j in paper['jobs'] if j['scenario']=='base' and j['case'].endswith('_R01')]
    for j in controls:
        require(sha(ARCHIVE/'routes'/(j['key']+'.json')) == paper['archived'][j['key']], j['key'])
    require(len(jobs)==180 and len(controls)==30, 'Incomplete development controls')
    return parent['source'], jobs, controls


def plan(workers):
    require(workers > 0 and sha(PAIRS/'checksums.json') == RELEASE, 'Invalid workers or input release')
    source, old, paper = references()
    source['experiments/joint_assignment/phase8_sensitivity.py'] = digest(Path(__file__).read_text(encoding='utf8').encode())
    hashes = json.loads((PAIRS/'checksums.json').read_bytes())
    for name in ('case_index.csv', 'design.json'):
        require(sha(PAIRS/name) == hashes[name], name)
    design = json.loads((PAIRS/'design.json').read_bytes())['relocated_sites']
    data = {}
    for r in rows(PAIRS/'case_index.csv'):
        if r['scenario'] not in ('base','relocate') or not r['case'].endswith('_R01'):
            continue
        path = PAIRS/r['file']
        for f in (path, path.with_name('config.json'), path.parents[1]/'economic.json'):
            require(sha(f) == hashes[f.relative_to(PAIRS).as_posix()], f)
        require(r['split']=='development' and r['sha256']==sha(path) and r['boxes']==r['orders']
                and r['case']==path.stem and (r['case'],r['scenario']) not in data, path)
        data[r['case'],r['scenario']] = r
    expected = {f'CS{h}_{n:03}_R01' for h in range(1, 6) for n in (7,20,50)}
    require(set(data)=={(c,s) for c in expected for s in ('base','relocate')}, 'Unexpected panel')
    sites, jobs = [], []
    for case in sorted(expected):
        base, moved = (data[case,s] for s in ('base','relocate'))
        require(base['sha256']==moved['source_sha256'], case)
        sites.append(site_pair(PAIRS/base['file'], PAIRS/moved['file'], design[base['hub']]))
        for level in LEVELS[1:]:
            row = moved if level=='relocate' else base
            p = configure(load(PAIRS/row['file']), level)
            spec = dict(case=case, scenario=level, file=row['file'], sha256=row['sha256'], seed=SEED,
                        seconds=SECONDS, orders=p.order_count, boxes=p.total, profile=p.cost_profile.hash,
                        e1_rate=p.distance_cost['e1'], e2_rate=K2, wash_minutes=WASHES.get(level,15))
            for pct in percentages(level):
                cap = (p.total*pct+99)//100
                for method in phase5.POLICIES:
                    jobs.append(dict(**spec, key=f'{level}_{case}_{cap}_{method}', policy=method,
                                     cap=cap, labels=[pct]))
            if level in PAPER_LEVELS:
                for method in PAPER:
                    jobs.append(dict(**spec, key=f'{level}_{case}_{method}', policy=method))
    count = Counter(j['policy'] for j in jobs)
    require(count==dict(fixed=270, sequential=270, joint=270, M1=60, M2=60)
            and len({j['key'] for j in jobs})==len(jobs), 'Duplicate tasks or wrong design')
    unique = len(expected)*(len(LEVELS)-1)
    return dict(anchors=ANCHORS, release=RELEASE, source=source, seed=SEED, seconds=SECONDS,
                iterations=phase5.ITERATIONS, workers=workers, threads_per_worker=1,
                platform=platform.system(), python=platform.python_version(), levels=list(LEVELS),
                serial_seconds=len(jobs)*SECONDS, transport_jobs=unique,
                net_serial_seconds=len(jobs)*SECONDS-(count['sequential']-unique)*SECONDS/2,
                controls=old, paper_controls=paper, relocations=sites, tasks=jobs)

def worker(folder, job):
    method = job['policy']
    try:
        p = instance(job)
        if method in PAPER:
            started = perf_counter()
            result = PAPER[method](p, max_time=SECONDS, max_iterations=phase5.ITERATIONS, seed=SEED)
            record = dict(result=result, wall=perf_counter()-started)
            result.pop('audit', None)
            require(result.get('objective_mode')=='cost' or result['info'].get('objective') is None, job['key'])
        else:
            p = p.with_options(pool_max=job['cap'], free_assignment=True)
            first = None
            if method=='sequential':
                # The transport step is identical across caps and always uses the full stock.
                first = caps.transport(p, dict(job, cap=p.total), folder)
            if first and not first['result']['feasible']:
                record = dict(result=None, reason='no_transport_assignment', wall=first['wall'])
            else:
                record = phase5.schedule(p, method, SEED, SECONDS, first)
                info = record['result']['info']
                require(info['objective_mode']=='total_cost' and info['pool_max']==job['cap'], job['key'])
            if first:
                record['first_sha256'] = sha(caps.first_path(folder, job))
        status = record['result']['info']['status'] if record['result'] else 'NO_SOLUTION_FOUND'
    except Exception as exc:
        status, record = 'ERROR', dict(error=f'{type(exc).__name__}: {exc}')
    caps.save(folder/'routes'/(job['key']+'.json'), dict(job=job, **record))
    return status


def run(folder, workers, stage, resume):
    manifest = plan(workers)
    if resume:
        require(json.loads((folder/'plan.json').read_bytes())==manifest, 'Inputs or code changed')
    else:
        folder.mkdir(parents=True, exist_ok=False)
        for name in ('routes','transport'):
            (folder/name).mkdir()
        caps.save(folder/'plan.json', manifest)
    jobs = manifest['tasks']
    print(len(jobs), 'new tasks, charged', manifest['serial_seconds'], 'net', manifest['net_serial_seconds'],
          'seconds, workers', workers, flush=True)
    if stage=='plan':
        return
    for key in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
        os.environ[key] = '1'
    # Only one transport writer per (case, level). Complete each cap before the next.
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for size in (7,20,50):
            for pct in (*caps.RATIOS, 0):
                batch = [j for j in jobs if j['orders']==size and j.get('labels',[0])[0]==pct
                         and (stage!='smoke' or j['case']=='CS1_007_R01')]
                pending = []
                for j in batch:
                    path = folder/'routes'/(j['key']+'.json')
                    if path.exists():
                        saved = json.loads(path.read_bytes())
                        require(saved['job']==j and 'error' not in saved, path)
                    else:
                        pending.append(j)
                if not pending:
                    continue
                counts = Counter()
                tasks = [pool.submit(worker, folder, j) for j in pending]
                for i, future in enumerate(as_completed(tasks),1):
                    counts[future.result()] += 1
                    if i%45==0 or i==len(tasks):
                        print(size, pct or 'paper', i, '/', len(tasks), dict(counts), flush=True)
                require(not counts['ERROR'], 'Inspect recorded errors before continuing')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--stage', choices=('plan','smoke','all'), default='all')
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.folder, args.workers, args.stage, args.resume)
