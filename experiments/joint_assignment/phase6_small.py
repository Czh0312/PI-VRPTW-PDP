"""Three-order mechanism checks with explicit mapping bounds and two MILP backends."""
import argparse
from collections import Counter
from dataclasses import replace
from itertools import product
import json
from math import inf, isclose
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from models.common.no_batch import NoBatchInstance
from models.routing.model_6.exact import solve_exact
from tools.data.build_current_benchmark import digest, read, write
from .bounds import distance_floor
from .common import BOX, EPS, K2, WASH, check_profile, table_csv
from .phase4 import check
from .phase6 import RATIOS, WASHES, variant
from .small import controlled, no_reissue_ledger, samples, third_stop_bound


def edge_cases():
    """Test both sides of a physical time bound and a route-cost crossing."""
    p = controlled(b=2, gap=132, clean=0).with_options(free_assignment=True)
    end = p.orders[2].delivery_window[1]
    # Two morning deliveries fill the pool. The first available empty
    # can serve the third only if its entire wash fits in the slack.
    slack = {s: end-third_stop_bound(p, s) for s in product(p.satellites, repeat=3)}
    for threshold in (slack['A', 'A', 'A'], max(slack.values())):
        for seconds in (threshold, threshold+1):
            day = replace(p.operating_policy, cleaning_duration=seconds)
            yield 'far_B_gap132', f'sec{seconds}', NoBatchInstance(
                p.network, p.orders, day, p.options, economic_config=p.cost_profile.config), (2,)
    p = controlled().with_options(free_assignment=True)
    c, d = p.orders[2].customer, p.depot
    # Switching the last trip from B to A changes one round trip on each layer.
    ratio = (p.distance('A', c)-p.distance('B', c))/(p.distance(d, 'B')-p.distance(d, 'A'))
    for label, delta in [('below', -.001), ('crossing', 0.), ('above', .001)]:
        yield 'base', label, p.with_options(e1_distance_cost=K2*(ratio+delta)), (2,)


def small_cases():
    for name, p in samples():
        city = name.startswith('CS')
        if not city and name not in ('base', 'far_B_gap132'):
            continue
        p = p.with_options(free_assignment=True)
        yield name, 'base', p, (3, 2, 1)
        for level in (*WASHES, *RATIOS):
            yield name, level, variant(p, level), (2,)
        if city:
            yield name, 'away', variant(p, 'away'), (3, 2, 1)
        if name == 'far_B_gap132':
            for minutes in (10, 13, 14, 16, 17, 20):
                day = replace(p.operating_policy, cleaning_duration=minutes*60)
                yield name, f'wash{minutes}', NoBatchInstance(p.network, p.orders, day, p.options,
                                                              economic_config=p.cost_profile.config), (2,)
        if name == 'base':
            for ratio in (2.25, 2.5, 3., 4., 4.5):
                yield name, f'ratio{ratio:g}', p.with_options(e1_distance_cost=K2*ratio), (2,)


def mapping_bounds(p):
    # The open outbound prefix and reversed pickup suffix may shortcut and
    # use the same metric only on a symmetric, triangle-inequality network.
    nodes = p.network.nodes
    if len({o.customer for o in p.orders}) != 3 or p.distance_cost['e2'] != K2:
        raise ValueError('Expected three distinct customers and unchanged van prices')
    for a, b in product(nodes, repeat=2):
        if abs(p.distance(a, b)-p.distance(b, a)) > 1e-10 or any(
                p.distance(a, b) > p.distance(a, k)+p.distance(k, b)+1e-10 for k in nodes):
            raise ValueError('Three-order bound requires a symmetric metric')
    return {s: [distance_floor(p, s, n, e1_rate=p.distance_cost['e1']) for n in (1, 2, 3)]
            for s in product(p.satellites, repeat=3)}


def certified(q, r, backend):
    i = r['info']
    if (i['backend'] != backend or i['objective_mode'] != q.objective_mode or i['pool_max'] != q.pool_max
            or i['free_assignment'] or i['restricted_trip_domain'] or i['seed'] != 42):
        raise ValueError('Wrong fixed problem or backend')
    if not r['feasible'] and i['status'] == 'INFEASIBLE' and i['proven_infeasible']:
        return inf
    if (not r['feasible'] or not i['proven_optimal'] or i['status'] != 'OPTIMAL'
            or i['bound'] is None or not isclose(i['bound'], i['objective'], abs_tol=EPS)):
        raise ValueError(f"Unclosed point: {backend} {i['status']} {i.get('objective')}")
    check(q, r)
    return i['objective']


def compute(folder, solve, edges=False):
    check_profile()
    folder.mkdir(parents=True, exist_ok=True)
    file = folder/'solutions.zip'
    if not solve and (folder/'checks.json').exists() and digest(file) != read(folder/'checks.json')['sha256']:
        raise ValueError('Changed three-order archive')
    rows, stats = [], Counter()
    with ZipFile(file, 'x' if solve else 'r', compression=ZIP_DEFLATED) as z:
        for name, level, p, limits in (edge_cases() if edges else small_cases()):
            bounds = mapping_bounds(p)
            customers = [o.customer for o in p.orders]

            def evaluate(sites, cap, transport):
                q = p.assigned(dict(zip(customers, sites))).with_options(
                    objective='transport' if transport else 'total_cost', pool_max=cap)
                key = f"{name}/{level}/{'transport' if transport else cap}/{'-'.join(sites)}.json"
                if solve:
                    data = {}
                    for backend in ('gurobi', 'highs'):
                        r = solve_exact(q, time_limit=30, backend=backend, seed=42)
                        r.pop('audit', None)
                        data[backend] = r
                    if transport and data['gurobi']['feasible']:
                        data['isolated'] = no_reissue_ledger(q, data['gurobi'])
                    z.writestr(key, json.dumps(data, allow_nan=False))
                else:
                    data = json.loads(z.read(key))
                a, b = (certified(q, data[k], k) for k in ('gurobi', 'highs'))
                if not isclose(a, b, abs_tol=EPS):
                    raise ValueError(f'Backend disagreement at {key}: {a}, {b}')
                if transport and a < inf and no_reissue_ledger(q, data['gurobi']) != data['isolated']:
                    raise ValueError('No-reissue inventory mismatch')
                stats['solved'] += 1
                stats['infeasible' if a == inf else 'optimal'] += 1
                return a

            # Find every optimal transport map, including ties. With three
            # unused boxes, all non-transport charges are constant.
            initial = {}
            best = inf
            for s, costs in sorted(bounds.items(), key=lambda x: x[1][2]):
                lower = costs[2]-3*(BOX+WASH)
                if lower > best+EPS:
                    break
                v = evaluate(s, 3, True)
                if v+EPS < lower:
                    raise ValueError('Invalid transport bound')
                initial[s] = v
                best = min(best, v)
            if best == inf:
                raise ValueError('First stage infeasible')
            chosen = [s for s in initial if initial[s] <= best+EPS]
            stats['screened'] += len(bounds)-len(initial)
            for cap in limits:
                def lower(s):
                    return min(bounds[s][:cap])
                # Evaluate all transport ties even when one already attains
                # the best bound. The second stage is free to reroute.
                values = {s: evaluate(s, cap, False) for s in chosen}
                staged = min(values.values())
                opt = staged
                for s in sorted(bounds, key=lower):
                    if lower(s) > opt+EPS:
                        break
                    if s not in values:
                        values[s] = evaluate(s, cap, False)
                        opt = min(opt, values[s])
                if any(values[s]+EPS < lower(s) for s in values):
                    raise ValueError('Invalid full-cost bound')
                stats['screened'] += len(bounds)-len(values)
                def names(keys, score, value):
                    return '|'.join('-'.join(s) for s in keys if score[s] < inf and score[s] <= value+EPS)
                rows.append(dict(case=name, level=level, cap=cap, wash_min=p.operating_policy.cleaning_duration/60,
                                 ratio=p.distance_cost['e1']/K2, candidates=len(bounds),
                                 transport=best, first_maps=names(chosen, initial, best),
                                 staged_maps=names(chosen, values, staged), joint_maps=names(values, values, opt),
                                 sequential=staged if staged < inf else None, joint=opt if opt < inf else None,
                                 saving_pct=100*(1-opt/staged) if staged < inf else None,
                                 outcome='both_infeasible' if opt == inf else 'joint_only' if staged == inf
                                 else 'strict' if opt+EPS < staged else 'tie'))
            if solve:
                print(name, level, stats['solved'], flush=True)
        if len(z.namelist()) != stats['solved']:
            raise ValueError('Unexpected three-order solutions')
    table_csv(folder/'comparison.csv', rows)
    report = dict(sha256=digest(file), points=len(rows), mapping_problems=stats,
                  outcomes=Counter(r['outcome'] for r in rows))
    write(folder/'checks.json', report)
    print(report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--solve', action='store_true')
    parser.add_argument('--edges', action='store_true', help='Use the second-by-second and price boundary cases')
    args = parser.parse_args()
    compute(args.folder, args.solve, args.edges)
