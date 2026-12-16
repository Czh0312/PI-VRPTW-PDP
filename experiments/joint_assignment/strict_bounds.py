"""Recompute valid lower bounds by case, assignment rights and actual tariff."""
import argparse
from collections import defaultdict
from pathlib import Path
from time import monotonic, sleep

from tools.data.build_jakarta import csv_bytes
from .phase8_cap_bounds import limits
from .phase8_cap_prices import paper_floors
from .strict_experiment import plan, read, require, caps, instance, sha
from .verify_strict import BLOCKS, block, check_first, output_files


def compute(folder, jobs, deadline):
    groups = defaultdict(list)
    for j in jobs:
        if j['model'] == 6:
            groups[j['scenario'], j['case']].append(j)
    data, all_points, forward = [], [], []
    for (level, case), group in groups.items():
        j = group[0]
        p = instance(j)
        path = caps.first_path(folder, j)
        while not path.exists() and monotonic() < deadline:
            sleep(2)
        first, code = check_first(folder, j, p)
        require(sha(path) == code, path)
        q = p.with_options(free_assignment=True, pool_max=p.total)
        curves = limits(q, first['result'].get('assignment'))
        for name, (minimum, curve) in curves.items():
            for n, value in curve.items():
                all_points.append(dict(case=case, scenario=level, policy=name,
                                       n=n, cost_lb=value, pool_lb=minimum))
        for job in group:
            low, costs = curves.get(job['policy'], (None, {}))
            cap = job['cap']
            data.append(dict(key=job['key'], pool_lb=low,
                             cost_lb=min((v for n, v in costs.items() if n <= cap), default=None),
                             bound_status='no_assignment' if low is None else
                             'cap_below_bound' if cap < low else 'bounded',
                             first_sha256=code))
        if level in ('strict', 'mixed', 'ratio1', 'ratio2', 'ratio5'):
            for name, floor in paper_floors(q).items():
                forward.append(dict(case=case, scenario=level, policy=name, transport_lb=floor))
    return {'limits.csv': csv_bytes(data), 'curves.csv': csv_bytes(all_points),
            'paper.csv': csv_bytes(forward)}


def run(folder, check, wait_seconds):
    spec = read(folder/'plan.json')
    require(plan(folder, spec['workers']) == spec, 'Plan changed')
    deadline = monotonic() + wait_seconds
    for name in BLOCKS:
        jobs = [j for j in spec['tasks'] if block(j) == name]
        dest = folder/'bounds'/name
        files = compute(folder, jobs, deadline)
        output_files(dest, files, check or dest.exists())
        print(name, len(files['limits.csv'].splitlines())-1, 'bounds', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--wait-seconds', type=int, default=0)
    args = parser.parse_args()
    run(args.folder, args.check, args.wait_seconds)
