"""Paired M5/M6 cold starts over Jakarta pool limits and time budgets."""
import argparse
import csv
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CAPS = (100, 80, 60, 50)
SEEDS = (42, 17, 97)
BUDGETS = (5, 20)
ITERATIONS = 1_000_000
ENV = dict(PYTHONHASHSEED='0', OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1')


def design(cases, budgets=BUDGETS, seeds=SEEDS, caps=CAPS):
    """Give each case and seed the same caps, rotating run order across pairs."""
    for seconds in budgets:
        for si, seed in enumerate(seeds):
            for ci, pct in enumerate(caps):
                for i, case in enumerate(cases):
                    q = int(case['customer_count'])
                    cap = (q * pct + 99) // 100
                    for m in ((5, 6) if (i + ci + si) % 2 == 0 else (6, 5)):
                        name = case['base_case_id']
                        yield dict(case=name, file=case['file'], orders=q, seed=seed,
                                   seconds=seconds, pct=pct, cap=cap, model=m,
                                   path=f'{seconds}s/seed{seed}/cap{pct}/{name}/M{m}')


def run_one(job, output):
    dest = output / job['path']
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, 'main.py', 'route', '--case', 'data/jakarta/' + job['file'],
           '--model', str(job['model']), '--pool-max', str(job['cap']), '--solver', 'alns',
           '--time', str(job['seconds']), '--iterations', str(ITERATIONS),
           '--seed', str(job['seed']), '--output', str(dest), '--no-snapshot']
    with dest.with_suffix('.log').open('x') as log:
        result = subprocess.run(cmd, cwd=ROOT, env={**os.environ, **ENV},
                                stdout=log, stderr=subprocess.STDOUT)
    if result.returncode or not (dest / 'result.json').is_file():
        print(job['path'], 'ERROR', flush=True)
        return False
    info = json.loads((dest / 'result.json').read_text())['info']
    print(job['path'], info['status'], info.get('objective'), info['runtime'], flush=True)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, default=6)
    parser.add_argument('--budgets', type=int, nargs='+', default=BUDGETS)
    parser.add_argument('--seeds', type=int, nargs='+', default=SEEDS)
    parser.add_argument('--caps', type=int, nargs='+', default=CAPS)
    parser.add_argument('--cases', nargs='+')
    args = parser.parse_args(argv)
    if (args.workers < 1 or min(args.budgets) < 1 or min(args.caps) < 1 or max(args.caps) > 100
            or min(args.seeds) < 0 or max(args.seeds) > 2_000_000_000):
        parser.error('Invalid worker count, budget, cap percentage or seed')
    with (ROOT / 'data/jakarta/case_index.csv').open(encoding='utf-8-sig') as f:
        cases = [r for r in csv.DictReader(f) if not args.cases or r['base_case_id'] in args.cases]
    if not cases or (args.cases and len(cases) != len(args.cases)):
        parser.error('Unknown or duplicate Jakarta case ID')
    jobs = list(design(cases, args.budgets, args.seeds, args.caps))
    if len({j['path'] for j in jobs}) != len(jobs):
        parser.error('Duplicate cap, budget or seed')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        parser.error('Use a new or empty output directory')
    plan = dict(python=sys.version, workers=args.workers, env=ENV, iterations=ITERATIONS, jobs=jobs)
    (output / 'plan.json').write_text(json.dumps(plan, indent=2))
    with ThreadPoolExecutor(args.workers) as pool:
        success = list(pool.map(lambda job: run_one(job, output), jobs))
    if not all(success):
        raise SystemExit(f'{success.count(False)} jobs failed, see individual logs')


if __name__ == '__main__':
    main()
