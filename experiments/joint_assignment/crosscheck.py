"""Cross-check all controlled cases with HiGHS, using the same M6 formulation."""
import argparse
import csv
from math import isclose
from pathlib import Path

from models.routing.model_6.exact import solve_exact
from .common import BOX, EPS, WASH, check_profile, table_csv
from .small import check_native, jobs, samples


def run(output):
    check_profile()
    rows = []
    for name, p in samples():
        if name.startswith('CS'):
            continue
        for sites, sub in jobs(p):
            r = solve_exact(sub, time_limit=15, backend='highs')
            a = check_native(sub, r)
            fixed = (BOX+WASH)*p.total if sub.objective_mode == 'transport' else 0.
            rows.append(dict(case=name, assignment='-'.join(sites), mode=sub.objective_mode, cap=sub.pool_max,
                             status=r['info']['status'], cost=a['objective']+fixed if a else None,
                             lower=r['info']['bound']+fixed if a else None))
    table_csv(output, rows)
    print(f'{len(rows)} HiGHS results')


def compare_backends(highs_path, gurobi_path):
    def index(path):
        indexed = {}
        with path.open(encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                if row['case'].startswith('CS'):
                    continue
                key = (row['case'], row['assignment'], row['mode'], row['cap'])
                if key in indexed:
                    raise ValueError(f'Duplicate row: {key}')
                indexed[key] = row
        return indexed

    first, second = index(highs_path), index(gurobi_path)
    if not first or first.keys() != second.keys():
        raise ValueError('Inconsistent controlled case coverage')
    for key, row in first.items():
        other = second[key]
        if row['status'] != other['status']:
            raise ValueError(f'Different solver statuses: {key}')
        if row['status'] == 'INFEASIBLE':
            continue
        # Both CSVs use total cost, including the constant for distinct boxes.
        if not isclose(float(row['cost']), float(other['cost']), abs_tol=EPS):
            raise ValueError(f'Different objectives: {key}')
    print(f'{len(first)} matching statuses and, where feasible, costs')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--replay', action='store_true', help='Compare existing solver tables')
    args = parser.parse_args()
    path = args.folder / 'highs.csv'
    if not args.replay:
        run(path)
    compare_backends(path, args.folder / 'subproblems.csv')
