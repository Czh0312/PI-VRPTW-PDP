"""Bound paper break-even prices and box lifetimes for the paired R01 pilot."""
import argparse
from math import isclose
from pathlib import Path

from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact.free_bounds import bound_info, site_floors
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import rows
from .phase8_pilot import jobs
from .phase8_scenarios import PAIRS, PROFILE, load, require


def intervals(folder):
    runs = {(r['scenario'], r['case'], r['policy']): r for r in rows(folder / 'results/runs.csv')}
    for task in jobs():
        if task['policy'] != 'M1':
            continue
        path = PAIRS / task['file']
        p = load(path).with_options(free_assignment=True)
        b = p.total
        require(p.pool_max == b and p.cost_profile.hash == PROFILE, path)
        minimum, records = site_floors(p, physical_bounds(p))
        used = {o.satellite for o in p.orders}
        mask = sum(1 << i for i, s in enumerate(p.satellites) if s in used)
        for model, policy in [(1, 'fixed'), (2, 'joint')]:
            paper = load(path, model)
            require(paper.cost_profile.hash == PROFILE and vars(p.fleet) == vars(paper.fleet)
                    and paper.satellites == p.satellites and paper.total == b
                    and all(paper.task(o.id, 'd')[1:] == p.task(o.id, 'd')[1:]
                            and paper.order_map[o.id].satellite == o.satellite for o in p.orders)
                    and all(p.distance(i, j) == paper.distance(i, j)
                            for i in p.network.nodes for j in p.network.nodes), path)
            # Column 3 prices only forward trips, without pickup, wash or stock.
            # At full demand the pool cap cannot restrict any delivery pair.
            # Column 4 may also include reusable-only van/stock inequalities.
            allowed = records if model == 2 else [r for r in records if r[0] == mask]
            bounds = bound_info(p, (minimum, allowed))
            tl, cl = bounds['transport'], bounds['total_cost']
            k = task['scenario'], task['case']
            x, y = runs[k + (f'M{model}',)], runs[k + (policy,)]
            tu, cu = float(x['transport']), float(y['objective'])
            tr, stock = float(y['transport']), int(y['pool'])
            require(tl <= min(tu, tr)+1e-6 and cl <= cu+1e-6 and minimum <= stock
                    and isclose(cu, tr+.1*b+.28*stock, abs_tol=1e-6)
                    and isclose(float(x['objective']), tu+3.10*b, abs_tol=1e-6), k)
            # Bound the optimum at fixed packaging prices, then invert the
            # price inequality. The best schedules may change with lifetime.
            cheap = cu < tl+3.10*b-1e-6
            margin_lo, margin_hi = tl+3*b-tr, tu+3*b-tl
            yield dict(scenario=k[0], case=k[1], paper=f'M{model}', policy=policy, boxes=b,
                       paper_transport_lb=tl, paper_transport_ub=tu, cycle_lb=cl, cycle_ub=cu,
                       price_lb=(cl-tu)/b, price_ub=(cu-tl)/b,
                       life_lb=14*minimum/margin_hi,
                       life_ub=14*stock/margin_lo if margin_lo > 0 else None,
                       pool_lb=minimum, feasible_pool_ub=stock, economic_pool_ub=stock if cheap else None,
                       saving_lb=tl+3.10*b-cu, saving_ub=tu+3.10*b-cl, certified_cheaper=cheap)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    data = list(intervals(args.folder))
    require(len(data) == 90, 'Expected 90 paper comparisons')
    path = args.folder / 'prices.csv'
    if args.check:
        require(path.read_bytes() == csv_bytes(data), 'Price intervals changed')
    else:
        with path.open('xb') as f:
            f.write(csv_bytes(data))
    print(sum(r['certified_cheaper'] for r in data), 'of', len(data), 'certified at 3.10 per box')
