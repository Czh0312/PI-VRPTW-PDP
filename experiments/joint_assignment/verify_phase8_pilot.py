"""Replay every R01 incumbent. Keep one row per task, including unresolved searches."""
import argparse
from collections import Counter, defaultdict
import json
from math import isclose
from pathlib import Path
from statistics import fmean, median, pstdev

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_reported_solution
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import json_bytes
from .common import replay
from .phase8_pilot import jobs, PAPER, RELEASE, SECONDS, source_hashes
from .phase8_scenarios import PAIRS, SCENARIOS, load, pressure, require, sha


def truck_stats(p, r, mapping):
    stats = dict(out_trips=0, back_trips=0, e1_trips=len(r['e1_trips']), e2_trips=len(r['e2_trips']),
                 colocated_trips=0, only_colocated=0, max_full_kg=0., max_full_vol=0.,
                 max_empty_kg=0., max_empty_vol=0.)
    depot = p.network.depot.id
    f = p.fleet
    dispatched = set()
    for trip in r['e1_trips']:
        stops = trip['events']
        same = [p.distance(depot, e['site_id']) == 0 for e in stops]
        stats['colocated_trips'] += any(same)
        stats['only_colocated'] += all(same)
        for k, prefix in (('d','full'), ('p','empty')):
            ids = []
            for e in stops:
                if e['kind'] != k:
                    continue
                if p.model_number == 6:
                    group = e['order_ids']
                else:
                    group = [o.id for o in p.orders if mapping[o.customer] == e['site_id']]
                require(e['quantity'] == sum(p.order_map[i].count for i in group), trip['trip_id'])
                ids.extend(group)
            if not ids:
                continue
            if k == 'd':
                stats['out_trips'] += 1
                begin = trip.get('loading_start', trip['departure'] - p.operating_policy.e1_load_time)
                require(not dispatched.intersection(ids) and all(
                    begin >= p.order_map[i].release_time for i in ids), trip['trip_id'])
                dispatched.update(ids)
            else:
                stats['back_trips'] += 1
            units = sum(p.order_map[i].count for i in ids)
            kg = units*f.container_weight + (sum(p.order_map[i].goods_weight for i in ids) if k == 'd' else 0)
            for dimension, ratio in [('kg', kg/f.e1_weight_cap), ('vol', units*f.container_volume/f.e1_volume_cap)]:
                name = f'max_{prefix}_{dimension}'
                require(ratio <= 1+1e-7, name)
                stats[name] = max(stats[name], ratio)
    require(dispatched == set(p.order_map), 'Incomplete dispatch')
    lower = pressure(p)
    require(stats['out_trips'] >= lower['delivery_lb'] and
            (p.model_number != 6 or stats['back_trips'] >= lower['pickup_lb']), 'Capacity bound violated')
    return stats


def validate(job, saved, p, *, e1_rate=.6592):
    method = job['policy']
    name = job['key']
    # Preserve the input map before locking the transport-first assignment.
    nearest = input_assignment(p)
    require(saved['job'] == job, name)
    row = dict(case=job['case'], hub=job['case'].split('_')[0], scenario=job['scenario'], policy=method,
               orders=len(p.orders), seed=job['seed'], **pressure(p), wall=saved.get('wall'),
               status='', reason='', first_replay=0, final_replay=0)
    if 'error' in saved:
        return dict(row, status='ERROR', reason=saved['error'])
    r = saved['result']
    if method == 'sequential':
        first = saved['first']['result']
        if first['feasible']:
            q = p.with_options(free_assignment=True, objective='transport')
            a = audit_reported_solution(q, first)
            require(a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles']==2, name)
            row['first_replay'] = 1
            p = p.assigned(first['assignment'])
        else:
            require(r is None and first['info']['status'] == 'NO_SOLUTION_FOUND', name)
            return dict(row, status='NO_SOLUTION_FOUND', reason='no_transport_assignment')
    elif method == 'joint':
        p = p.with_options(free_assignment=True)
    info = r['info']
    status = info['status']
    if info.get('objective') is None:
        require(status in ('NO_SOLUTION_FOUND', 'INFEASIBLE', 'NO_SOLUTION'), (name, status))
        return dict(row, status='INFEASIBLE' if info.get('proven_infeasible') else 'NO_SOLUTION_FOUND',
                    reason='scheduling')
    require((info['objective_mode'] == 'total_cost' and r['feasible']) if p.model_number == 6
            else r['objective_mode'] == 'cost', name)
    audit = replay(p, r)
    if p.model_number == 6:
        require(audit_reported_solution(p, r)['valid'], name)
    assignment = r.get('assignment', input_assignment(p))
    require(set(assignment) == {o.customer for o in p.orders}, name)
    if not p.free_assignment:
        require(assignment == input_assignment(p), name)
    pool = r['container_pool_size']
    d = audit['distances']
    require(p.cost_profile.rates['e1_distance_cost_per_km'] == e1_rate
            and p.cost_profile.rates['e2_distance_cost_per_km'] == .19288, name)
    transport = d['e1']*e1_rate + d['e2']*.19288
    package = .28*pool + .10*p.total if p.model_number == 6 else 3.10*p.total
    require(isclose(transport + package, info['objective'], abs_tol=1e-6), name)
    return dict(row, status='FEASIBLE', final_replay=1, objective=info['objective'], transport=transport,
                packaging=package, pool=pool, e1_km=d['e1'], e2_km=d['e2'],
                active_sites=len(set(assignment.values())), candidates=len(p.satellites),
                changed_nearest=sum(assignment[o.customer] != nearest[o.customer] for o in p.orders),
                **truck_stats(p, r, assignment))


def paired(rows):
    for (case, scenario), runs in rows.items():
        for a,b in [('sequential','joint'), ('fixed','joint'), ('M1','fixed'), ('M2','joint')]:
            if a not in runs:
                continue
            x, y = runs[a], runs[b]
            require(x['boxes'] == y['boxes'], case)
            common = x['final_replay'] and y['final_replay']
            gain = x['objective'] - y['objective'] if common else None
            tie = abs(gain) <= 1e-6 if common else False
            label = ('tie' if tie else 'win' if gain > 0 else 'loss') if common else (
                'left_only' if x['final_replay'] else 'right_only' if y['final_replay'] else 'neither')
            record = dict(case=case, hub=x['hub'], orders=x['orders'], boxes=x['boxes'], scenario=scenario,
                          reference=a, alternative=b, result=label, left_cost=x.get('objective'),
                          right_cost=y.get('objective'), gain=gain, gain_pct=100*gain/x['objective'] if common else None,
                          paper_break_even=None, lifetime_periods=None)
            if common and a in PAPER:
                # Equal-cost thresholds holding the paired feasible schedules fixed.
                record['paper_break_even'] = (y['objective'] - x['transport']) / y['boxes']
                margin = x['objective'] - y['transport'] - .1*y['boxes']
                record['lifetime_periods'] = 14*y['pool']/margin if margin > 0 else 'no_finite_threshold'
            yield record


def summarize(pairs):
    for scenario in SCENARIOS:
        group = [r for r in pairs if r['scenario'] == scenario]
        for ref, alt in dict.fromkeys((r['reference'], r['alternative']) for r in group):
            for size in (0, 7, 20, 50):
                block = [r for r in group if r['reference']==ref and r['alternative']==alt
                         and (not size or r['orders'] == size)]
                common = [r for r in block if r['gain'] is not None]
                groups = Counter(r['result'] for r in block)
                gains = [r['gain'] for r in common]
                yield dict(scenario=scenario, orders=size or 'all', reference=ref, alternative=alt, n=len(block),
                           common=len(common), left_only=groups['left_only'], right_only=groups['right_only'],
                           neither=groups['neither'], wins=groups['win'], ties=groups['tie'], losses=groups['loss'],
                           mean_gain=fmean(gains) if gains else None, median_gain=median(gains) if gains else None,
                           sd_gain=pstdev(gains) if gains else None,
                           pooled_gain_pct=100*sum(gains)/sum(r['left_cost'] for r in common) if gains else None)


def audit(folder):
    plan = json.loads((folder / 'plan.json').read_bytes())
    tasks = list(jobs())
    require(plan['release']==RELEASE and plan['tasks']==tasks and len(tasks)==585, 'Trial plan changed')
    if plan['source'] != source_hashes():
        # Replay the immutable pre-improvement R01 manifest only. A new
        # pilot must still use the live sources and its own matching plan.
        require(sha(folder / 'plan.json') == '88fd3cc87d988704d7af521ee48f7062ab7faef6b0fc7ec658c3b969415a32ba',
                'Pilot source version differs')
        print('Replaying the archived R01 pilot with the current independent audit')
    outputs, by_case = [], defaultdict(dict)
    for job in tasks:
        result = json.loads((folder / 'routes' / (job['key']+'.json')).read_bytes())
        path, method = PAIRS / job['file'], job['policy']
        p = load(path, int(method[1]) if method in PAPER else 6)
        row = validate(job, result, p)
        outputs.append(row)
        by_case[row['case'], row['scenario']][method] = row
    pairs = list(paired(by_case))
    summary = list(summarize(pairs))
    columns = dict.fromkeys(k for r in outputs for k in r)
    checks = dict(release=RELEASE, tasks=len(outputs), seed=42, seconds=SECONDS,
                  status=Counter(r['status'] for r in outputs), paired_comparisons=len(pairs),
                  intermediate_replays=sum(r['first_replay'] for r in outputs),
                  final_replays=sum(r['final_replay'] for r in outputs))
    return {'checks.json': json_bytes(checks), 'runs.csv': csv_bytes(outputs, list(columns)),
            'pairs.csv': csv_bytes(pairs), 'summary.csv': csv_bytes(summary)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('report', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    files = audit(args.folder)
    if args.check:
        for name, data in files.items():
            require((args.report / name).read_bytes() == data, name)
    else:
        args.report.mkdir(parents=True, exist_ok=False)
        for name, data in files.items():
            (args.report / name).write_bytes(data)
    print(files['checks.json'].decode())
