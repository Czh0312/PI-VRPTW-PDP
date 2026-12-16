"""Separate longer fixed-warehouse checks near the observed price crossings."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from models.routing.model_6.exact import solve_exact
from tools.data.build_current_benchmark import digest
from .common import PROFILE, check_profile, problems
from .phase4 import check
from .phase5 import paths, schedule

TARGETS = {7: (2,), 20: (7, 8, 9, 10), 50: (18, 20, 23, 25)}
SEED = 23


def runs():
    for n, limits in TARGETS.items():
        for cap in limits:
            for path in paths(n):
                yield path, cap, 'exact' if n == 7 else 'alns'


def run(args):
    path, cap, method = args
    p = problems(path)[6].with_options(pool_max=cap)
    if method == 'exact':
        result = solve_exact(p, time_limit=30, seed=SEED, milp_options=dict(threads=1, compact_e2=True))
        if result['feasible']:
            check(p, result)
    else:
        result = schedule(p.with_options(free_assignment=True), 'fixed', SEED, 20.)['result']
    result.pop('audit', None)
    return dict(case=path.stem, cap=cap, sha256=digest(path), profile=PROFILE.hash,
                method=method, seed=SEED, seconds=30 if method == 'exact' else 20, result=result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    check_profile()
    with ZipFile(args.folder/'fixed.zip', 'x', compression=ZIP_DEFLATED) as z, ProcessPoolExecutor(6) as executor:
        for row in executor.map(run, runs()):
            info = row['result']['info']
            print(row['case'], row['cap'], info['status'], info.get('objective'), info.get('bound'), flush=True)
            z.writestr(f"{row['case']}_{row['cap']}.json", json.dumps(row, allow_nan=False))
