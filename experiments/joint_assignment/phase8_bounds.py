"""Check free-assignment lower bounds and replay locked solutions after the timed pilot."""
import argparse
import json
from math import isclose
from pathlib import Path

from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact.free_bounds import bound_info, site_floors
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import rows
from .common import replay
from .phase8_pilot import jobs, PAPER
from .phase8_scenarios import PAIRS, load, require


def certificates(folder):
    runs = {(r['scenario'], r['case'], r['policy']): r for r in rows(folder / 'results/runs.csv')}
    panel = {}
    for task in jobs():
        if task['policy'] not in PAPER:
            panel.setdefault((task['scenario'], task['case']), {})[task['policy']] = task
    require(len(panel) == 165, 'Unknown R01 panel')
    for (scenario, case), methods in panel.items():
        p = load(PAIRS / methods['joint']['file']).with_options(free_assignment=True)
        physical = physical_bounds(p)
        require(not physical['infeasibility'], (scenario, case))
        limits = bound_info(p, site_floors(p, physical))
        nearest = {o.customer: min(p.satellites, key=lambda s: (p.distance(s, o.customer), s))
                   for o in p.orders}
        entry = dict(scenario=scenario, case=case, orders=p.order_count, boxes=p.total,
                     interval_lb=physical['pool_lower_bound'], pool_lb=limits['min_pool'],
                     transport_lb=limits['transport'], cost_lb=limits['total_cost'])
        for policy, task in methods.items():
            row = runs[scenario, case, policy]
            entry[policy] = None
            if row['status'] == 'NO_SOLUTION_FOUND':
                continue
            path = folder / 'pilot/routes' / (task['key'] + '.json')
            saved = json.loads(path.read_bytes())
            require(saved['job'] == task and row['status'] == 'FEASIBLE', task['key'])
            r = saved['result']
            a = replay(p, r)
            # A locked assignment is a candidate for the free problem as-is.
            cost = a['objective']
            changed = sum(r['assignment'][o.customer] != nearest[o.customer] for o in p.orders)
            require(isclose(cost, float(row['objective']), abs_tol=1e-6)
                    and changed == int(row['changed_nearest'])
                    and limits['min_pool'] <= a['minimum_pool_for_schedule']
                    and limits['transport'] <= a['transport_cost'] + 1e-6
                    and limits['total_cost'] <= cost + 1e-6, task['key'])
            entry[policy] = cost
        # Only the original joint incumbent enters this gap. No warm starts or substitutions.
        joint, locked = entry['joint'], entry['sequential']
        entry['joint_gap_pct'] = 100*(joint-entry['cost_lb'])/joint if joint is not None else None
        entry['cheaper_sequential'] = joint is not None and locked is not None and locked < joint-1e-6
        yield entry


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    folder = args.folder
    results = list(certificates(folder))
    output = folder / 'bounds.csv'
    if args.check:
        require(output.read_bytes() == csv_bytes(results), 'Bounds changed')
    else:
        with output.open('xb') as f:
            f.write(csv_bytes(results))
    print(len(results), 'settings,', sum(r['cheaper_sequential'] for r in results),
          'joint incumbents more expensive than the locked route')
