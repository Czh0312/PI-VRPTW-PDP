"""Compare one native free-assignment MILP per point with the frozen fixed-site optima."""
import argparse
from collections import Counter
import csv
from dataclasses import replace
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from models.common.domain.instance import ProblemInstance
from models.common.no_batch import NoBatchInstance
from models.common.no_batch.audit import audit_reported_solution
from models.routing.model_6.exact import solve_exact
from tools.configuration.loader import PROJECT_ROOT
from tools.data.build_current_benchmark import digest, read, write
from .common import BOX, DATA, EPS, WASH, check_profile, problems, table_csv
from .small import check_native, definition, no_reissue_ledger, samples

REFERENCE = PROJECT_ROOT / 'output/experiments/m6_optimality_20261216/comparison.csv'


def scenarios():
    for name, base in samples():
        yield name, base.with_options(free_assignment=True)
        excluded = {s for s in base.satellites if base.distance(base.depot, s) == 0}
        if not excluded:
            continue
        # Preserve the exact distance and travel matrices on the remaining nodes.
        nodes = {k: v for k, v in base.network.nodes.items() if k not in excluded}
        fallback = next(s for s in base.satellites if s in nodes)
        orders = [replace(o, satellite=fallback) if o.satellite in excluded else o for o in base.orders]
        network = ProblemInstance(nodes, read(DATA / 'design.json')['fleet'], speed=base.network.speed,
                                  distance_matrix={i: {j: base.distance(i, j) for j in nodes} for i in nodes},
                                  travel_time_matrix={i: {j: base.network.travel_time(i, j) for j in nodes}
                                                      for i in nodes})
        yield name+'_away', NoBatchInstance(network, orders, base.operating_policy, {'free_assignment': True},
                                             economic_config=base.cost_profile.config)


def jobs(base):
    yield 'transport', base.with_options(objective='transport')
    for cap in range(1, base.total+1):
        yield f'cap{cap}', base.with_options(pool_max=cap)


def generate(folder, seconds):
    folder.mkdir(parents=True, exist_ok=True)
    with ZipFile(folder / 'solutions.zip', 'x', compression=ZIP_DEFLATED) as archive:
        for name, base in scenarios():
            for tag, p in jobs(base):
                result = solve_exact(p, time_limit=seconds, seed=42, milp_options={'threads': 1})
                info = result['info']
                print(name, tag, info['status'], info.get('objective'), round(info['runtime'], 2), flush=True)
                result.pop('audit', None)
                item = dict(inputs=definition(p), result=result)
                if tag == 'transport' and result['feasible']:
                    item['no_reissue'] = no_reissue_ledger(p, result)
                archive.writestr(f'{name}/{tag}.json', json.dumps(item, allow_nan=False))


def check_seven(folder, solve):
    """Keep the time-limited illustration separate from the three-order certificates."""
    path = DATA / 'small/CS4_007.csv'
    p = problems(path)[6].with_options(free_assignment=True)
    for method, budget in [('alns', dict(seed=42, max_time=10, max_iterations=100000)),
                           ('exact', dict(seed=42, time_limit=70, milp_options=dict(threads=1, compact_e2=True)))]:
        out = folder / f'CS4_007_{method}.json'
        if solve:
            if out.exists():
                raise ValueError(f'Use an empty output directory: {out}')
            from models.routing.model_6.alns import solve_alns
            result = (solve_alns if method == 'alns' else solve_exact)(p, **budget)
            write(out, dict(case=path.name, case_sha256=digest(path), economic_profile_hash=p.cost_profile.hash,
                            budget=budget, result=result))
        item = read(out)
        r = item['result']
        i = r['info']
        if (item['case_sha256'] != digest(path) or item['budget'] != budget or i['method'] != method
                or not i['free_assignment'] or i['pool_max'] != p.pool_max or not r['feasible']
                or item['economic_profile_hash'] != p.cost_profile.hash):
            raise ValueError(f'Unexpected CS4 run: {method}')
        audit = audit_reported_solution(p, r)
        if not audit['valid'] or not audit['periodic_replay']['valid']:
            raise ValueError(f'CS4 replay failed: {method}')
        if (i.get('bound') is not None and i['bound'] > audit['objective'] + EPS
                or method == 'alns' and (i['proven_optimal'] or i['proven_infeasible'])):
            raise ValueError(f'Invalid proof claim: {method}')
        print(path.name, method, i['status'], audit['objective'], i.get('bound'), i.get('gap'))


def verify(folder):
    with REFERENCE.open(encoding='utf-8-sig', newline='') as f:
        reference = {(x['case'], int(x['cap'])): x for x in csv.DictReader(f)}
    counts, rows = Counter(), []
    path = folder / 'solutions.zip'
    hashes = dict(archive_sha256=digest(path), reference_sha256=digest(REFERENCE))
    if (folder / 'checks.json').exists():
        saved = read(folder / 'checks.json')
        if any(saved[k] != v for k, v in hashes.items()):
            raise ValueError('Changed archive or reference')
    with ZipFile(path) as archive:
        for name, base in scenarios():
            previous = None
            counts['scenarios'] += 1
            for tag, p in jobs(base):
                item = json.loads(archive.read(f'{name}/{tag}.json'))
                r = item['result']
                i = r['info']
                if (item['inputs'] != definition(p) or not i['free_assignment'] or i['threads'] != 1
                        or i['gurobi_optimality_tol'] != 1e-9 or i['seed'] != 42 or i['mip_start_supplied']):
                    raise ValueError(f'Unexpected run: {name}/{tag}')
                audit = check_native(p, r)
                counts[i['status']] += 1
                transport = tag == 'transport'
                key = (name, p.pool_max)
                target = reference[key] if transport else reference.pop(key)
                expected = target['no_reissue_cost' if transport else 'joint']
                choices = target['transport_choices' if transport else 'joint_choices'].split('|')
                cost = assignment = pool = None
                if audit:
                    if not audit_reported_solution(p, r)['valid']:
                        raise ValueError(f'Invalid solution: {name}/{tag}')
                    assignment = '-'.join(r['assignment'][o.customer] for o in p.orders)
                    cost = audit['objective']
                    pool = audit['minimum_pool_for_schedule']
                    if transport:
                        if no_reissue_ledger(p, r) != item['no_reissue']:
                            raise ValueError('Invalid separate no-reissue ledger')
                        cost += (BOX + WASH) * p.total
                        pool = p.total
                    if assignment not in choices or not expected or abs(cost - float(expected)) > EPS:
                        raise ValueError(f'Disagreement: {name}/{tag}, {assignment}, {cost}, {target}')
                elif expected:
                    raise ValueError(f'Lost feasible solution: {name}/{tag}')
                if not transport:
                    if previous is not None:
                        witness = audit_reported_solution(p, previous)
                        if not audit or not witness['valid'] or cost > witness['objective'] + EPS:
                            raise ValueError(f'Nonmonotone: {name}/{tag}')
                        counts['replayed_tighter_caps'] += 1
                    previous = r if audit else None
                rows.append(dict(case=name, mode='no_reissue' if transport else 'total_cost', cap=p.pool_max,
                                 status=i['status'], pool=pool, assignment=assignment, cost=cost, reference=expected,
                                 native_objective=i.get('objective'), native_bound=i.get('bound'), seconds=i['runtime']))
        if reference or len(rows) != len(archive.namelist()):
            raise ValueError('Incomplete comparison')
    table_csv(folder / 'comparison.csv', rows)
    write(folder / 'checks.json', dict(counts=counts, points=len(rows), **hashes))
    print(counts, len(rows), 'matched')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--solve', action='store_true')
    parser.add_argument('--seven', action='store_true', help='Also check the full CS4 seven-order example')
    parser.add_argument('--seconds', type=float, default=60)
    args = parser.parse_args()
    check_profile()
    if args.solve:
        generate(args.folder, args.seconds)
    verify(args.folder)
    if args.seven:
        check_seven(args.folder, args.solve)
