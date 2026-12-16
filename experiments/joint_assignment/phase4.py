"""Paired M6 experiments using cold starts, identical budgets and audited plans."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from models.common.no_batch.audit import audit_reported_solution
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.exact import solve_exact
from tools.data.build_current_benchmark import digest, write
from .common import DATA, PROFILE, check_profile, problems

SIZES = {7: 'small', 20: 'medium', 50: 'large'}
SEEDS = (42, 17, 97)


def instances(size, pct=100):
    for path in sorted((DATA / SIZES[size]).glob('CS*.csv')):
        p = problems(path)[6].with_options(free_assignment=True, pool_max=(size * pct + 99) // 100)
        assert p.total == size and p.objective_mode == 'total_cost'
        yield path, p


def check(p, r):
    if r['feasible']:
        a = audit_reported_solution(p, r)
        if not a['valid'] or not a['periodic_replay']['valid'] or a['periodic_replay']['cycles'] != 2:
            raise ValueError(a['errors'])
    elif r['info']['status'] != 'NO_SOLUTION_FOUND':
        raise ValueError(r['info'])


def run(folder, method, version, sizes, pct, seconds, long=False):
    check_profile()
    folder.mkdir(parents=True, exist_ok=True)
    enabled = version == 'new'
    if long:
        if (method, version, sizes, pct, seconds) != ('exact', 'new', [50], 100, 70):
            raise ValueError('The additional CS1 run uses exact new --sizes 50 --seconds 70')
        path, p = next(instances(50))
        target = folder / f'{path.stem}_long.json'
        if target.exists():
            raise FileExistsError(target)
        r = solve_exact(p, time_limit=seconds, seed=SEEDS[0], milp_options=dict(compact_e2=True, threads=1))
        check(p, r)
        write(target, dict(case=path.stem, sha256=digest(path), profile=PROFILE.hash, seconds=seconds, result=r))
        return
    for size in sizes:
        target = folder / f'{method}_{version}_{size}_{pct}.zip'
        with ZipFile(target, 'x', compression=ZIP_DEFLATED) as z:
            for path, p in instances(size, pct):
                for seed in (SEEDS if method == 'alns' else SEEDS[:1]):
                    if method == 'alns':
                        r = solve_alns(p, max_time=seconds, max_iterations=100000, seed=seed, pool_search=enabled)
                    else:
                        r = solve_exact(p, time_limit=seconds, seed=seed, milp_options=dict(
                            compact_e2=True, threads=1, free_bounds=enabled))
                    i = r['info']
                    print(path.stem, method, version, pct, seed, i['status'], i.get('objective'),
                          r.get('container_pool_size'), i.get('bound'), round(i['runtime'], 3), flush=True)
                    check(p, r)
                    r.pop('audit', None)
                    record = dict(case=path.stem, sha256=digest(path), profile=PROFILE.hash, version=version,
                                  seconds=seconds, cap_pct=pct, result=r)
                    z.writestr(f'{path.stem}_{seed}.json', json.dumps(record, allow_nan=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('method', choices=('alns', 'exact'))
    parser.add_argument('version', choices=('old', 'new'))
    parser.add_argument('--sizes', type=int, choices=SIZES, nargs='+', required=True)
    parser.add_argument('--pct', type=int, default=100)
    parser.add_argument('--seconds', type=float, required=True)
    parser.add_argument('--long', action='store_true', help='Recheck only CS1_050 at 70 seconds')
    args = parser.parse_args()
    run(args.folder, args.method, args.version, args.sizes, args.pct, args.seconds, args.long)
