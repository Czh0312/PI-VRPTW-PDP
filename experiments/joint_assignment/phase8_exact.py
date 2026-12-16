"""A small multi-container certificate: split and merge clean supply across whole orders."""
import argparse
from dataclasses import replace
from itertools import product
import json
from math import isclose
from pathlib import Path

from models.common.no_batch import NoBatchInstance
from models.common.no_batch.audit import audit_reported_solution
from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact import solve_exact
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import json_bytes
from .small import controlled
from .phase8_scenarios import require


def instance(direction):
    base = controlled()
    orders = []
    for i, o in enumerate(base.orders):
        double = i == 2
        early = double if direction == 'split' else not double
        window = base.orders[0 if early else 2]
        orders.append(replace(o, count=2 if double else 1,
                              delivery_window=window.delivery_window, pickup_window=window.pickup_window))
    return NoBatchInstance(base.network, orders, base.operating_policy,
                           dict(free_assignment=True, objective='total_cost'), economic_config=base.cost_profile.config)


def points():
    for direction in ('split', 'merge'):
        p = instance(direction)
        require(p.order_count == 3 and p.total == 4 and physical_bounds(p)['pool_lower_bound'] == 2, direction)
        for cap in (1, 2, 3, 4):
            problem = p.with_options(pool_max=cap)
            for backend in ('gurobi', 'highs'):
                yield (direction, cap, backend, 'joint'), problem
            if cap >= 2:
                for sites in product(p.satellites, repeat=len(p.orders)):
                    mapping = {o.customer: s for o, s in zip(p.orders, sites)}
                    yield (direction, cap, 'gurobi', ''.join(sites)), problem.assigned(mapping)


def run(folder, check=False):
    if not check:
        folder.mkdir(parents=True, exist_ok=False)
    results, values = [], {}
    for key, p in points():
        direction, cap, backend, assignment = key
        path = folder / ('_'.join(map(str, key)) + '.json')
        if check:
            r = json.loads(path.read_bytes())
        else:
            r = solve_exact(p, time_limit=30, seed=42, backend=backend,
                            milp_options=dict(threads=1, compact_e2=backend == 'highs'))
            r.pop('audit', None)
            path.write_bytes(json_bytes(r))
        info = r['info']
        require(info['objective_mode'] == 'total_cost' and info['pool_max'] == cap and
                info['backend'] == backend and info['seed'] == 42, key)
        if cap == 1:
            require(info['proven_infeasible'] and not r['feasible'], key)
        else:
            require(info['proven_optimal'] and r['feasible'], (key, info['status']))
            audit = audit_reported_solution(p, r)
            require(audit['valid'] and audit['periodic_replay']['cycles'] == 2 and
                    audit['periodic_replay']['valid'] and audit['container_balance'] ==
                    {'issued': 4, 'returned_to_depot': 4}, (key, audit['errors']))
            require(isclose(audit['objective'], audit['transport_cost']+.28*r['container_pool_size']+.4,
                            abs_tol=1e-6), key)
            values[key] = audit['objective']
        results.append(dict(direction=direction, pool_cap=cap, backend=backend, assignment=assignment,
                            status=info['status'], objective=info.get('objective'), pool=r.get('container_pool_size'),
                            bound=info.get('bound'), seconds=info['runtime']))
    for direction in ('split', 'merge'):
        previous = float('inf')
        for cap in (2, 3, 4):
            best = min(x for (d, k, _, s), x in values.items() if d == direction and cap == k and s != 'joint')
            require(best <= previous+1e-6, (direction, cap, 'monotonicity'))
            previous = best
            for backend in ('gurobi', 'highs'):
                require(isclose(best, values[direction, cap, backend, 'joint'], abs_tol=1e-6), (direction, cap))
    summary = folder / 'points.csv'
    if check:
        require(summary.read_bytes() == csv_bytes(results), 'Changed exact summary')
    else:
        summary.write_bytes(csv_bytes(results))
    print(len(results), 'points,', len(values), 'optima,', len(results)-len(values), 'infeasibility proofs')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    run(args.folder, args.check)
