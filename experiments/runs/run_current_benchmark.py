"""Run selected cases from the current six-model benchmark."""
import argparse
from datetime import datetime
import math
from pathlib import Path

from cli.multibatch import run_case
from cli.no_batch import run_case as run_no_batch
from models.common.period_cost import JointCostProfile
from tools.configuration.benchmark import case_info, case_paths
from tools.configuration.loader import (
    BENCHMARK_ROOT, PROJECT_ROOT, load_json, load_routing_case, resolve_dataset_root, resolve_project_path, use_replay_paths,
)
from tools.configuration.snapshots import collect_source_hashes, git_provenance, project_source_files
from tools.data.build_current_benchmark import read, write


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', default=str(BENCHMARK_ROOT), help='Dataset directory with small/medium/large case tables')
    parser.add_argument('--models', nargs='+', type=int, choices=range(1, 7), required=True)
    parser.add_argument('--cases', nargs='+')
    parser.add_argument('--sizes', nargs='+', choices=('small', 'medium', 'large'))
    parser.add_argument('--solver', choices=('exact', 'alns'), required=True)
    parser.add_argument('--seconds', type=float, required=True)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--output')
    parser.add_argument('--fixed-work-window', action='store_true',
                        help='Use dataset hours (automatic for comparisons across packaging types)')
    parser.add_argument('--m6-free-assignment', action='store_true',
                        help='Optimize the warehouse of each customer in M6 only')
    parser.add_argument('--per-run-snapshot', action='store_true',
                        help='Copy source_snapshot/ into every individual case folder instead of once at study root')
    parser.add_argument('--replay-bundle', action='store_true',
                        help='Run from frozen sources and inputs, then save a restorable replay.zip')
    parser.add_argument('--replay-input-paths', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error('--seconds must be positive and finite')
    if not 0 <= args.seed <= 2_000_000_000:
        parser.error('--seed must be between 0 and 2000000000')
    if args.m6_free_assignment and 6 not in args.models:
        parser.error('--m6-free-assignment requires model 6')
    out = (resolve_project_path(args.output) if args.output else
           PROJECT_ROOT/'output/current/benchmark'/datetime.now().strftime('%Y%m%dT%H%M%S_%f'))
    if args.replay_input_paths:
        with use_replay_paths(read(args.replay_input_paths), out):
            return run(args, parser, out)
    return run(args, parser, out)


def run(args, parser, out):
    dataset = resolve_dataset_root(args.dataset)
    # Keep blind cases out of implicit batches. A frozen bundle already contains
    # exactly the selected inputs, and must not consult the development index.
    paths = case_paths(dataset)
    if not args.replay_input_paths and not args.cases and (
            dataset == PROJECT_ROOT / 'data/jakarta_v2' or
            ((dataset / 'development.csv').is_file() and (dataset / 'design.json').is_file()
             and read(dataset / 'design.json').get('version') == 'jakarta_v2')):
        from experiments.joint_assignment.phase8_inputs import development_paths
        allowed = set(development_paths(dataset))
        paths = [p for p in paths if p in allowed]
    rows = []
    for path in paths:
        reference = path.relative_to(PROJECT_ROOT) if path.is_relative_to(PROJECT_ROOT) else path
        rows.append(dict(case_info(path), case_path=reference.as_posix()))
    known = {row['base_case_id'] for row in rows}
    if args.cases and set(args.cases) - known:
        parser.error(f'Unknown case IDs: {sorted(set(args.cases)-known)}')
    jobs = [{**row, 'model': model} for row in rows
            if (not args.cases or row['base_case_id'] in args.cases)
            and (not args.sizes or row['size'] in args.sizes)
            for model in range(1, 7) if model in args.models]
    if not jobs:
        parser.error('No cases matched the selection')
    # Single-use models always use the dataset calendar. Match it for both
    # packaging types in a mixed study, including when replaying a bundle.
    fixed = args.fixed_work_window or min(args.models) <= 2 < max(args.models)
    plan = dict(solver=args.solver, seconds_per_case=args.seconds, seed=args.seed,
                fixed_work_window=fixed, jobs=jobs)
    if 6 in args.models:
        plan['m6_free_assignment'] = args.m6_free_assignment
    if args.dry_run:
        for job in jobs:
            print(f"M{job['model']} {job['base_case_id']} {job['case_path']}")
        return plan
    if out.exists() and any(out.iterdir()):
        parser.error(f'Use a new or empty directory: {out}')
    if args.replay_bundle:
        from tools.data.benchmark_bundle import create_bundle

        return create_bundle(dataset, plan, out, per_run_snapshot=args.per_run_snapshot)
    # Check every selected model before spending any solver budget.
    inputs = [load_routing_case(job['case_path'], model=job['model'], use_pool_config=False)
              for job in jobs]
    profiles = {JointCostProfile(load_json(cfg['economic_config'])).hash for cfg, _ in inputs}
    if len(profiles) != 1:
        raise ValueError('Cannot compare models with different economic profiles')
    plan['economic_profile_hash'] = profiles.pop()
    shared_snapshot = not (args.per_run_snapshot or args.replay_input_paths)
    write(out/'plan.json', {**plan, **git_provenance(),
                           'source_sha256': collect_source_hashes(out, project_source_files(),
                                                                  copy_files=shared_snapshot)})
    results = []
    for job, (config, fleet) in zip(jobs, inputs):
        path = Path(job['case_path'])
        number, case_id = job['model'], job['base_case_id']
        run_dir = out/f'M{number}_{case_id}'
        row = dict(model=number, case=case_id, path=run_dir.name)
        try:
            if fixed:
                config['no_work_window'] = False
            config.update(solver=args.solver, seed=args.seed, alns_time=args.seconds,
                          exact_time=args.seconds)
            if number == 6:
                row['free_assignment'] = args.m6_free_assignment
                if args.m6_free_assignment:
                    config['no_batch_options'] = {**config.get('no_batch_options', {}), 'free_assignment': True}
            if number == 5 and args.solver == 'exact':
                # The formal cross-model study compares independent cold runs.
                config['m5_calendar_start'] = False
            result = (run_no_batch if number == 6 else run_case)(
                config, fleet, case_path=path, output=run_dir, snapshot=args.per_run_snapshot)
            info = result['info']
            audit = result.get('audit', {})
            row.update(status=info['status'], valid=audit.get('valid', False),
                       periodic_replay=audit.get('periodic_replay', {}).get('valid', False),
                       objective_mode=info.get('objective_mode', result.get('objective_mode', 'distance')),
                       objective=info.get('objective'), proven_optimal=info.get('proven_optimal', False),
                       proven_infeasible=info.get('proven_infeasible', False))
        except (OSError, ValueError, RuntimeError) as exc:
            row.update(status='ERROR', valid=False, error=str(exc))
        results.append(row)
        write(out/'summary.json', results)
    return results


if __name__ == '__main__':
    main()
