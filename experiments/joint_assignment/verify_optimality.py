"""Compare native Gurobi results to the frozen three-order study, without repair."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
from zipfile import ZipFile

from tools.configuration.loader import PROJECT_ROOT
from tools.data.build_current_benchmark import digest, read, write
from .bounds import floor
from .common import BOX, DATA, EPS, WASH, check_profile, table_csv
from .small import check_caps, check_native, definition, jobs, no_reissue_ledger, policy_tables, samples, solve

BASE = PROJECT_ROOT / 'output/experiments/joint_assignment_20261216/small'


def verify(folder):
    check_profile()
    frozen = read(BASE / 'checks.json')
    if any(digest(DATA / k) != v for k, v in frozen['input_sha256'].items()):
        raise ValueError('Changed input data')
    with (BASE / 'subproblems.csv').open(encoding='utf-8-sig', newline='') as f:
        reference = {(x['case'], x['assignment'], x['mode'], int(x['cap'])): x for x in csv.DictReader(f)}
    counts, changes, comparisons = Counter(), [], []
    archive = folder / 'solutions.zip'
    with ZipFile(archive) as z:
        for name, p in samples():
            batch = json.loads(z.read(name+'.json'))
            if batch['inputs'] != definition(p) or len(batch['records']) != len(p.satellites)**p.total * (p.total+1):
                raise ValueError(f'Wrong input or coverage: {name}')
            rows = []
            for (sites, sub), record in zip(jobs(p), batch['records']):
                r = record['result']
                info = r['info']
                mode, cap = sub.objective_mode, sub.pool_max
                label = '-'.join(sites)
                key = name, label, mode, cap
                previous = reference.pop(key)
                if (record['sites'] != list(sites) or info['backend'] != 'gurobi'
                        or info['gurobi_optimality_tol'] != 1e-9 or info['seed'] != 42
                        or info['threads'] != 1 or info['mip_start_supplied']):
                    raise ValueError(f'Unexpected run: {key}')
                a = check_native(sub, r)
                counts[info['status']] += 1
                old = float(previous['gurobi_cost']) if previous['gurobi_cost'] else None
                cost = lower = pool = None
                if a:
                    transport = mode == 'transport'
                    if transport and no_reissue_ledger(sub, r) != record['no_reissue']:
                        raise ValueError(f'Non-reissue mismatch: {key}')
                    cost = a['objective']+((BOX+WASH)*p.total if transport else 0)
                    pool = p.total if transport else a['minimum_pool_for_schedule']
                    if name.startswith('CS'):
                        lower = floor(p, sites, mode, cap)
                        if cost < lower-EPS:
                            raise ValueError(f'Below physical bound: {key}')
                        counts['attained' if cost <= lower+EPS else 'bounded'] += 1
                    if old is None or abs(cost-float(previous['cost'])) > EPS:
                        raise ValueError(f'New result differs from checked reference: {key}, {cost}, {previous["cost"]}')
                    if abs(cost-old) > EPS:
                        changes.append(dict(case=name, assignment=label, mode=mode, cap=cap, before=old,
                                            after=cost, highs=float(previous['highs_cost']), saving=old-cost))
                elif previous['status'] != 'INFEASIBLE':
                    raise ValueError(f'Lost feasible plan: {key}')
                rows.append(dict(case=name, assignment=label, mode=mode, cap=cap,
                                 old=old, cost=cost, lower=lower, pool=pool))
            counts['assignments'] += len(rows)//4
            counts['violations_before'] += len(check_caps(rows, 'old'))
            counts['violations_after'] += len(check_caps(rows, 'cost'))
            comparisons.extend(policy_tables(p, rows, p.satellites)[0])
            hub = {s for s in p.satellites if p.distance(p.depot, s) == 0}
            if hub:
                away = [dict(x, case=name+'_away') for x in rows if hub.isdisjoint(x['assignment'].split('-'))]
                comparisons.extend(policy_tables(p, away, set(p.satellites)-hub)[0])
    if reference or counts['violations_after']:
        raise ValueError('Incomplete or non-monotone native results')
    table_csv(folder / 'comparison.csv', comparisons)
    table_csv(folder / 'changes.csv', changes)
    write(folder / 'checks.json', dict(counts=counts, changed=len(changes), archive_sha256=digest(archive),
                                       reference_sha256=digest(BASE / 'subproblems.csv')))
    print(counts, 'changes', len(changes))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--solve', action='store_true', help='Generate a new native archive before verification')
    args = parser.parse_args()
    if args.solve:
        check_profile()
        solve(args.folder, 15)
    verify(args.folder)
