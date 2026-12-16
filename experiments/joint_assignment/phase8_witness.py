"""Supplementary feasibility check, separate from every timed paired comparison."""
import argparse
from collections import defaultdict
import json
from pathlib import Path

from models.common.cycle.assignment import input_assignment
from models.common.no_batch import audit_solution
from models.routing.model_6.alns.consolidation import _local_routes
from models.routing.model_6.alns.evaluator import evaluate
from models.routing.model_6.alns.state import Route, State
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import rows, json_bytes
from .phase8_scenarios import PAIRS, load, require


def direct(problem, rotation, split):
    """Deliver by release wave, then collect all empties in one visit per used site."""
    p, f = problem.operating_policy, problem.fleet
    waves, sites = defaultdict(list), defaultdict(list)
    for o in problem.orders:
        waves[o.release_time, o.satellite].append(o)
        sites[o.satellite].append(o)
    state = State()
    free = [p.cycle_start] * f.e1_count
    def dispatch(s, orders, kind, release):
        v = min(range(len(free)), key=free.__getitem__)
        begin = max(free[v], release)
        t = (begin + (p.e1_load_time if kind=='d' else 0) + problem.travel(problem.depot,s)
             + problem.service(s))
        free[v] = t + problem.travel(s,problem.depot) + p.depot_return_unload_time + p.e1_turnaround_time
        state.routes['e1'].append(Route('e1', problem.depot, v, [(o.id,kind) for o in orders]))
        return t

    for (release, site), orders in sorted(waves.items(), key=lambda x: (
            x[0][0], min(o.delivery_window[1] for o in x[1]), -len(x[1]), x[0][1])):
        supply = dispatch(site, orders, 'd', release)
        groups = defaultdict(list)
        for o in orders:
            groups[o.delivery_window if split else ()].append(o)
        for k in sorted(groups):
            vans = _local_routes(problem, site, groups[k], supply)
            if not vans:
                return None
            for i, van in enumerate(vans):
                if rotation:
                    van.vehicle = i % f.e2_per_sat_count
                state.routes['e2'].append(van)
    for site, orders in sorted(sites.items(), key=lambda item: max(o.pickup_window[1] for o in item[1])):
        dispatch(site, orders, 'p', 0)
    value = evaluate(problem, state)
    if value and value['result']['feasible']:
        result = value['result']
        result.pop('audit')
        result['assignment'] = input_assignment(problem)
        return result


def check(problem, r):
    for mode in (False, True):
        a = audit_solution(problem.with_options(free_assignment=mode), r)
        require(a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles']==2, a['errors'])
        require(a['container_balance'] == dict(issued=problem.total, returned_to_depot=problem.total), 'balance')
    return a


def verify(report, output, rerun=False):
    pending = defaultdict(list)
    for row in rows(report / 'runs.csv'):
        if row['status']=='NO_SOLUTION_FOUND' and row['policy'] in ('fixed','joint','sequential'):
            pending[row['scenario'],row['case']].append(row['policy'])
    if not rerun:
        output.mkdir(parents=True, exist_ok=False)
    results = []
    for (scenario, case), policies in sorted(pending.items()):
        path, = (PAIRS / scenario).glob(f'*/{case}.csv')
        p = load(path)
        target = output / f'{scenario}_{case}.json'
        if rerun:
            r = json.loads(target.read_bytes())
        else:
            r = None
            for split in (True, False):
                for rotate in (True, False):
                    r = direct(p, rotate, split)
                    if r:
                        break
                if r:
                    break
            target.write_bytes(json_bytes(r))
        a = check(p, r) if r else None
        results.append(dict(scenario=scenario, case=case, unresolved_policies='|'.join(policies),
                            feasible_fixed_and_free=bool(a), pool=a['minimum_pool_for_schedule'] if a else None,
                            cost=a['cost']['total'] if a else None))
    if results:
        table = output / 'witnesses.csv'
        if rerun:
            require(table.read_bytes() == csv_bytes(results), 'Witnesses differ')
        else:
            table.write_bytes(csv_bytes(results))
    print('Supplementary feasible cases',sum(r['feasible_fixed_and_free'] for r in results),'of',len(results))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    verify(args.report, args.output, args.check)
