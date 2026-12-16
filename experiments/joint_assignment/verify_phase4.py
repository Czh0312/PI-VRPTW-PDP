"""Replay the M6 experiments and compare independently derived lower and upper bounds."""
import argparse
import json
from math import isfinite
from pathlib import Path
from statistics import mean
from zipfile import ZipFile

from models.common.no_batch.audit import audit_solution
from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact.free_bounds import bound_info, site_floors
from models.routing.model_6.exact.model import build_model
from models.routing.model_6.exact.solution import extract_solution
from tools.data.build_current_benchmark import digest, read, write
from .common import BOX, EPS, PROFILE, check_profile, table_csv
from .phase4 import SEEDS, SIZES, check, instances


def validate(record, path, p, method, version, seed, seconds, pct, floor):
    r = record['result']
    i = r['info']
    if (record['case'] != path.stem or record['sha256'] != digest(path) or record['profile'] != PROFILE.hash
            or record['seconds'] != seconds or record['version'] != version or record['cap_pct'] != pct
            or i['method'] != method or i['seed'] != seed or i['pool_max'] != p.pool_max
            or not i['free_assignment'] or i['restricted_trip_domain'] or i['objective_mode'] != 'total_cost'):
        raise ValueError(f'Wrong scenario for {path.stem}/{method}/{version}/{seed}')
    check(p, r)
    if method == 'alns':
        if (not r['feasible'] or i['status'] != 'FEASIBLE' or i['proven_infeasible'] or i['proven_optimal']
                or i['iterations'] > 100000 or i.get('pool_search', False) != (version == 'new')):
            raise ValueError(f'Invalid heuristic result: {path.stem}')
    else:
        if (i['backend'] != 'gurobi' or i['time_limit'] != seconds or i.get('threads', 1) != 1
                or i.get('mip_start_supplied', False) or i.get('gurobi_optimality_tol', 1e-9) != 1e-9
                or not i.get('compact_e2', True) or i['proven_infeasible']):
            raise ValueError(f'Invalid MILP run: {path.stem}')
        limits = i.get('free_bounds')
        if version == 'new':
            if not limits or any(abs(limits[k]-v) > EPS for k, v in floor.items()):
                raise ValueError(f'Cannot reproduce lower bound: {path.stem}')
        elif limits:
            raise ValueError(f'Enhanced MILP marked as baseline: {path.stem}')
    if r['feasible'] and i['objective'] + EPS < floor['total_cost']:
        raise ValueError(f'Lower bound exceeds replayed cost: {path.stem}')
    return r


def load_group(folder, cases, method, version, size, pct, hashes):
    path = folder / f'{method}_{version}_{size}_{pct}.zip'
    hashes[path.name] = digest(path)
    seeds, seconds = (SEEDS, 6) if method == 'alns' else (SEEDS[:1], 30)
    group = {}
    with ZipFile(path) as z:
        for source, problem, floor in cases:
            for seed in seeds:
                key = source.stem, seed
                record = json.loads(z.read(f'{source.stem}_{seed}.json'))
                group[key] = validate(record, source, problem, method, version, seed, seconds, pct, floor)
        if len(z.namelist()) != len(group):
            raise ValueError(f'Unexpected archive members: {path}')
    return group


def summarize(rows):
    def avg(k):
        return mean(r[k] for r in rows)
    wins = sum(r['saving'] > EPS for r in rows)
    losses = sum(r['saving'] < -EPS for r in rows)
    return dict(size=rows[0]['size'], cap_pct=rows[0]['cap_pct'], cap=rows[0]['cap'], pairs=len(rows),
                old_cost=avg('old_cost'), new_cost=avg('new_cost'), saving_pct=100*avg('saving')/avg('old_cost'),
                old_pool=avg('old_pool'), new_pool=avg('new_pool'), transport_saving=avg('transport_saving'),
                pool_saving=avg('pool_saving'), old_e1=avg('old_e1'), new_e1=avg('new_e1'),
                old_e2=avg('old_e2'), new_e2=avg('new_e2'), old_sites=avg('old_sites'), new_sites=avg('new_sites'),
                improved_after_seed=sum(r['improved_after_seed'] for r in rows),
                wins=wins, ties=len(rows)-wins-losses, losses=losses,
                fewer_boxes=sum(r['old_pool'] > r['new_pool'] for r in rows),
                more_boxes=sum(r['old_pool'] < r['new_pool'] for r in rows),
                mean_gap_pct=avg('gap_pct'), closed=sum(r['closed'] for r in rows))


def locked_plan(p, result):
    """Check representability only. This restricted MILP supplies no global bound."""
    model, ctx = build_model(p, compact_e2=True)
    offset = p.operating_policy.cycle_start
    model.eq(ctx['pool'], result['container_pool_size'])
    for customer, site in result['assignment'].items():
        model.eq(ctx['assignment'][customer, site], 1)
    for layer, routes in ctx['routes'].items():
        for base in sorted({r['base'] for r in routes}):
            slots = [r for r in routes if r['base'] == base]
            trips = sorted((t for t in result[layer+'_trips'] if t.get('satellite_id', p.depot) == base),
                           key=lambda t: t['loading_start'])
            if len(trips) > len(slots):
                raise ValueError('Insufficient trip slots')
            labels = {}
            for index, r in enumerate(slots):
                model.eq(r['used'], int(index < len(trips)))
                if index >= len(trips):
                    continue
                t = trips[index]
                vehicle = labels.setdefault(t['vehicle_id'], len(labels))
                model.eq(r['vehicle'][vehicle], 1)
                for v, field in [('start', 'loading_start'), ('departure', 'departure'), ('end', 'return_complete')]:
                    model.eq(r[v], t[field]-offset)
                sequence = []
                for e in t['events']:
                    ids = e['order_ids'] if layer == 'e1' else [e['order_id']]
                    for oid in ids:
                        a = oid, e['kind']
                        model.eq(ctx['times'][layer][a], e['start']-offset)
                        model.eq(r['order_assignments'][a], 1)
                    sequence.append((e['site_id'], e['kind']) if layer == 'e1' else a)
                model.eq(r['first'][sequence[0]], 1)
                model.eq(r['last'][sequence[-1]], 1)
                for edge in zip(sequence, sequence[1:]):
                    model.eq(r['arcs'][edge], 1)
    raw = model.solve('highs', 15)
    if raw['x'] is None:
        raise ValueError(f"Cannot embed schedule: {raw['message']}")
    audit = audit_solution(p, extract_solution(ctx, raw['x']))
    objective = result['info']['objective']
    if (not audit['valid'] or not audit['periodic_replay']['valid'] or abs(audit['objective']-objective) > EPS
            or abs(model.objective.value(raw['x'])-objective) > EPS):
        raise ValueError('Locked plan changed after extraction')
    return audit['objective']


def verify(folder, witnesses=False):
    check_profile()
    paired, bounds, summary, hashes, locked, replayed = [], [], [], {}, [], []
    for size in SIZES:
        for pct in (100, 60):
            cases = [(path, p, bound_info(p, site_floors(p, physical_bounds(p)))) for path, p in instances(size, pct)]
            if len(cases) != 5:
                raise ValueError(f'Expected five hubs for {size} orders')
            old, new = [load_group(folder, cases, 'alns', v, size, pct, hashes) for v in ('old', 'new')]
            if pct == 100:
                wide = {path.stem: (p, floor['total_cost']) for path, p, floor in cases}
                wide_old, wide_new = old, new
                native = load_group(folder, cases, 'exact', 'new', size, pct, hashes)
                base = load_group(folder, cases, 'exact', 'old', size, pct, hashes) if size == 7 else {}
            rows = []
            for path, p, floor in cases:
                name, lb = path.stem, floor['total_cost']
                seen = {}
                for seed in SEEDS:
                    a, b = old[name, seed], new[name, seed]
                    x, y = a['info'], b['info']
                    if pct == 60:
                        relaxed, loose_lb = wide[name]
                        for version, tight, loose in [('old', a, wide_old), ('new', b, wide_new)]:
                            check(relaxed, tight)
                            loose_cost = loose[name, seed]['info']['objective']
                            tight_cost = tight['info']['objective']
                            if loose_lb > tight_cost + EPS:
                                raise ValueError(f'Wide lower bound exceeds tight feasible cost: {name}')
                            replayed.append(dict(case=name, seed=seed, version=version, tight_cap=p.pool_max,
                                                 wide_cap=relaxed.pool_max, tight_cost=tight_cost, wide_cost=loose_cost,
                                                 wide_more_expensive=loose_cost > tight_cost + EPS))
                    saving = x['objective'] - y['objective']
                    transport = x['transport_cost'] - y['transport_cost']
                    boxes = a['container_pool_size'] - b['container_pool_size']
                    if abs(saving - transport - BOX*boxes) > EPS:
                        raise ValueError(f'Cost components do not balance: {name}/{seed}')
                    if witnesses and size == 7:
                        signature = json.dumps([b[k] for k in ('assignment', 'e1_trips', 'e2_trips',
                                                               'container_pool_size')], sort_keys=True)
                        if signature not in seen:
                            seen[signature] = seed, locked_plan(p, b)
                        first, cost = seen[signature]
                        locked.append(dict(case=name, cap=p.pool_max, seed=seed, checked_seed=first,
                                           highs_locked_cost=cost, alns_cost=y['objective'], lower=lb))
                    rows.append(dict(case=name, size=size, cap_pct=pct, cap=p.pool_max, seed=seed,
                                     lower=lb, old_cost=x['objective'], new_cost=y['objective'],
                                     old_pool=a['container_pool_size'], new_pool=b['container_pool_size'],
                                     old_transport=x['transport_cost'], new_transport=y['transport_cost'],
                                     old_e1=a['cost_components']['e1_distance'], new_e1=b['cost_components']['e1_distance'],
                                     old_e2=a['cost_components']['e2_distance'], new_e2=b['cost_components']['e2_distance'],
                                     old_sites=len(set(a['assignment'].values())), new_sites=len(set(b['assignment'].values())),
                                     improved_after_seed=(y.get('supply_objective') is not None
                                                          and y['objective'] + EPS < y['supply_objective']),
                                     saving=saving, transport_saving=transport, pool_saving=BOX*boxes,
                                     gap_pct=100*(y['objective']-lb)/y['objective'],
                                     closed=abs(y['objective']-lb) <= EPS,
                                     old_seconds=x['runtime'], new_seconds=y['runtime']))
                if pct != 100:
                    continue
                key = name, SEEDS[0]
                i, j = native[key]['info'], base.get(key, {}).get('info', {})
                exact = [r for r in (base.get(key), native[key]) if r]
                extra = folder / f'{name}_long.json'
                if extra.exists():
                    hashes[extra.name] = digest(extra)
                    record = dict(version='new', cap_pct=pct, **read(extra))
                    exact.append(validate(record, path, p, 'exact', 'new', SEEDS[0], 70, pct, floor))
                upper = min(new[name, s]['info']['objective'] for s in SEEDS)
                witness = min([upper] + [old[name, s]['info']['objective'] for s in SEEDS]
                              + [r['info']['objective'] for r in exact if r['feasible']])
                for r in exact:
                    k = r['info']
                    for label in ('bound', 'best_bound'):
                        v = k.get(label)
                        if v is not None and (not isfinite(v) or v > witness + EPS):
                            raise ValueError(f'Inconsistent {label}: {name}/{v}/{witness}')
                bounds.append(dict(case=name, size=size, old_status=j.get('status'), old_native=j.get('bound'),
                                   new_status=i['status'], new_native=i.get('bound'), new_primal=i.get('objective'),
                                   analytic=lb, min_pool_lb=floor['min_pool'], best_new_alns=upper,
                                   gap_pct=100*(upper-lb)/upper, closed=abs(upper-lb) <= EPS,
                                   variables=i.get('variables'), constraints=i.get('constraints'),
                                   build_seconds=i.get('build_seconds'), native_seconds=i.get('mip_runtime')))
            paired.extend(rows)
            summary.append(summarize(rows))
    report = dict(profile=PROFILE.hash, tolerance=EPS, alns_replayed=2*len(paired), paired=len(paired),
                  closed=sum(row['closed'] for row in paired), exact_runs=len(bounds)+5,
                  tighter_caps_replayed=len(replayed),
                  wide_more_expensive={v: sum(r['wide_more_expensive'] for r in replayed if r['version'] == v)
                                       for v in ('old', 'new')},
                  extra_runs=sum(k.endswith('.json') for k in hashes),
                  losses=[(r['case'], r['cap'], r['seed']) for r in paired if r['saving'] < -EPS],
                  archive_sha256=hashes)
    target = folder / 'checks.json'
    if target.exists() and read(target)['archive_sha256'] != hashes:
        raise ValueError('Changed experiment archives')
    for name, rows in [('paired', paired), ('summary', summary), ('bounds', bounds), ('caps', replayed)]:
        table_csv(folder / f'{name}.csv', rows)
    if locked:
        table_csv(folder / 'witnesses.csv', locked)
    write(target, report)
    print(report['alns_replayed'], 'ALNS schedules replayed,', report['closed'], 'new costs match the floor')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--witnesses', action='store_true', help='Embed the seven-order plans in HiGHS')
    args = parser.parse_args()
    verify(args.folder, args.witnesses)
