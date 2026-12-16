"""Replay paired M6 cap runs. Never replace the original status or objective."""
import argparse
from collections import Counter, defaultdict
import json
from math import isclose
from pathlib import Path
from time import monotonic, sleep

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_reported_solution
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import json_bytes
from .common import BOX, K1, K2, WASH, EPS
from .phase8_caps import PAIRS, PROFILE, SEED, SECONDS, first_path, load, phase5, plan, require, sha
from .phase8_scenarios import pressure
from .small import no_reissue_ledger
from .verify_phase8_pilot import truck_stats


def check_solution(problem, result, key):
    info = result['info']
    require(info['objective_mode'] == problem.objective_mode and info['pool_max'] == problem.pool_max
            and not info['proven_optimal'] and not info['proven_infeasible'], key)
    if not result['feasible']:
        require(info['status'] == 'NO_SOLUTION_FOUND' and info.get('objective') is None, key)
        return None
    require(info['status'] == 'FEASIBLE' and result['model'] == 6, key)
    a = audit_reported_solution(problem, result)
    require(a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles'] == 2, key)
    require(a['container_balance'] == {'issued': problem.total, 'returned_to_depot': problem.total}, key)
    return a


def check_first(folder, job, base):
    path = first_path(folder, job)
    saved = json.loads(path.read_bytes())
    r = saved['result']
    info = r['info']
    require(saved['sha256'] == job['sha256'] and saved['seed'] == info['seed'] == SEED
            and info['free_assignment'] and info['iterations'] <= phase5.ITERATIONS//2, path)
    q = base.with_options(free_assignment=True, pool_max=base.total, objective='transport')
    if check_solution(q, r, job['key']):
        require(saved['no_reissue'] == no_reissue_ledger(q, r), path)
    return saved, sha(path)


def check_job(folder, job, base, prior, *, profile=PROFILE, e1_rate=K1):
    path = folder/'routes'/(job['key']+'.json')
    data = json.loads(path.read_bytes())
    key, method = job['key'], job['policy']
    require(data['job'] == job and base.total == job['boxes'] and base.order_count == job['orders']
            and base.cost_profile.hash == profile and base.objective_mode == 'total_cost'
            and base.distance_cost == {'e1': e1_rate, 'e2': K2}, key)
    p = base.with_options(pool_max=job['cap'], free_assignment=(method == 'joint'))
    row = dict(key=key, case=job['case'], hub=job['case'].split('_')[0], scenario=job['scenario'],
               policy=method, orders=job['orders'], seed=job['seed'], cap=job['cap'], pct=job['labels'][0],
               **pressure(p), status='NO_SOLUTION_FOUND', reason='', wall=data.get('wall'), charge=0.,
               first_iterations=0, initial_source=data.get('locked_seed'), final_replay=0)
    if 'error' in data:
        return dict(row, status='ERROR', reason=data['error'])
    r = data['result']
    if method == 'sequential':
        first, code = prior
        require(data['first_sha256'] == code, key)
        step = first['result']
        row.update(charge=first['wall'], first_iterations=step['info']['iterations'])
        if not step['feasible']:
            require(r is None and data['reason'] == 'no_transport_assignment', key)
            return dict(row, reason='no_transport_assignment')
        p = p.assigned(step['assignment'])
        if data.get('locked_seed') == 'transport':
            require(step['container_pool_size'] <= p.pool_max, key)
    info = r['info']
    require(data['policy'] == method and info['seed'] == SEED and info['free_assignment'] == p.free_assignment
            and isclose(data['first_seconds'], row['charge']) and data['wall'] >= row['charge']
            and 0 < data['solver_seconds'] <= SECONDS-row['charge']+1e-7
            and info['iterations'] <= data['iteration_limit'] == phase5.ITERATIONS-row['first_iterations'], key)
    row.update(iterations=info['iterations'], evaluations=info['evaluations'],
               construction_evaluations=info.get('supply_evaluations', 0)+data.get('locked_evaluations', 0))
    a = check_solution(p, r, key)
    if a is None:
        return dict(row, reason='scheduling')
    mapping = r['assignment']
    require(p.free_assignment or mapping == input_assignment(p), key)
    pool = a['minimum_pool_for_schedule']
    km = a['distances']
    fee = e1_rate*km['e1'] + K2*km['e2']
    packaging = BOX*pool + WASH*base.total
    require(pool <= job['cap'] and isclose(info['objective'], fee+packaging, abs_tol=EPS), key)
    # All three routes must also be legal under the same free cap.
    if not p.free_assignment:
        free = base.with_options(free_assignment=True, pool_max=job['cap'])
        require(check_solution(free, r, key) is not None, key)
    return dict(row, status='FEASIBLE', final_replay=1, objective=info['objective'],
                transport=fee, packaging=packaging, pool=pool, reused=base.total-pool,
                e1_km=km['e1'], e2_km=km['e2'], candidates=len(base.satellites),
                active_sites=len(set(mapping.values())),
                changed_nearest=sum(mapping[o.customer] != o.satellite for o in base.orders),
                **truck_stats(p, r, mapping))


def audit(folder, pilot, wait_seconds=0):
    deadline = monotonic() + wait_seconds
    manifest = json.loads((folder/'plan.json').read_bytes())
    expected = plan(manifest['workers'])
    # Only this exact development pilot used the earlier supply ordering.
    if pilot and sha(folder/'plan.json') == '530bba4795b714f4cf109bfc2605f48f3eaa1d23cb2a1f15dacac4dce446ee89':
        name = 'models/routing/model_6/alns/supply.py'
        expected['source'][name] = manifest['source'][name]
    require(manifest == expected, 'Input, source or task manifest differs')
    groups = defaultdict(list)
    for job in manifest['tasks']:
        if not pilot or job['batch'] == 'pilot':
            groups[job['scenario'], job['case']].append(job)
    runs, sources = [], {}
    transport_ok = 0
    for jobs in groups.values():
        first = jobs[0]
        base = load(PAIRS/first['file'])
        prior = check_first(folder, first, base)
        transport_ok += prior[0]['result']['feasible']
        sources[first_path(folder, first).relative_to(folder).as_posix()] = prior[1]
        for job in jobs:
            path = folder / 'routes' / (job['key']+'.json')
            # Workers atomically publish complete JSON. An optional reader
            # can overlap the last cap once all transport records exist.
            while wait_seconds and not path.exists() and monotonic() < deadline:
                sleep(1)
            row = check_job(folder, job, base, prior)
            runs.append(row)
            name = 'routes/'+job['key']+'.json'
            sources[name] = sha(folder/name)
    checks = dict(plan_sha256=sha(folder/'plan.json'), seed=SEED, seconds=SECONDS,
                  inputs=len(groups), tasks=len(runs), status=Counter(r['status'] for r in runs),
                  transport_replays=transport_ok, final_replays=sum(r['final_replay'] for r in runs),
                  fixed_to_free_replays=sum(r['final_replay'] for r in runs if r['policy'] != 'joint'))
    return {'checks.json': json_bytes(checks), 'sources.json': json_bytes(sources),
            'runs.csv': csv_bytes(runs, list(dict.fromkeys(k for r in runs for k in r)))}


def output_files(report, files, check):
    if not check:
        report.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        if check:
            require((report/name).read_bytes() == data, name)
        else:
            with (report/name).open('xb') as f:
                f.write(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--pilot', action='store_true')
    parser.add_argument('--wait-seconds', type=int, default=0,
                        help='After transport finishes, allow this long for the last atomic route writes')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    files = audit(args.folder, args.pilot, args.wait_seconds)
    output_files(args.folder/('pilot_audit' if args.pilot else 'audit'), files, args.check)
    print(files['checks.json'].decode())
