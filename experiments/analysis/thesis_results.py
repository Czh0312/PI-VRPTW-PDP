"""Pair two run_current_benchmark studies. Use only audited per-period costs."""
from argparse import ArgumentParser
import csv
import json
import math
from pathlib import Path


PAIRS = ((1, 2), (3, 4), (1, 3), (2, 4), (3, 5), (5, 6))


def finite(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and abs(value) < 1e100)


def close(a, b):
    return finite(a) and finite(b) and math.isclose(a, b, abs_tol=1e-5, rel_tol=1e-7)


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def measure(case, model, solver, plan, result, manifest, status):
    row = dict(case=case, model=model, solver=solver, seconds=plan['seconds_per_case'],
               seed=plan['seed'], status=status, audited=False, optimal=False, infeasible=False,
               ub=None, lb=None, profile=manifest.get('economic_profile_hash'))
    if result is None:
        return row
    info, audit = result['info'], result.get('audit') or {}
    mode = info.get('objective_mode', result.get('objective_mode'))
    expected = 'total_cost' if model == 6 else 'cost'
    if (result.get('model') != model or result.get('solver') != solver
            or mode != expected or info.get('seed', plan['seed']) != plan['seed']):
        raise ValueError(f'{case} M{model} {solver} inconsistent model, objective or seed')
    if solver == 'exact':
        if model == 6 and info.get('backend') != 'gurobi':
            raise ValueError('M6 study requires Gurobi')
        cfg = info.get('solver_config', {})
        if (info.get('mip_start_supplied') or cfg.get('mip_start') or cfg.get('partition_presolve')
                or cfg.get('custom_callback') or info.get('restricted_trip_domain')):
            raise ValueError('Use a direct, unrestricted cold solve')
    if info.get('warm_start_objective') is not None or info.get('restricted_trip_domain'):
        raise ValueError('Use a cold solve on the original trip domain')
    row.update(status=info['status'], mode=mode, runtime_s=info.get('runtime'),
               formulation_s=info.get('build_time', info.get('build_seconds')),
               gurobi_assembly_s=info.get('gurobi_build_seconds'), optimize_s=info.get('mip_runtime'),
               gurobi=info.get('gurobi_version'), variables=info.get('variables'),
               constraints=info.get('constraints'), nodes=info.get('node_count', info.get('nodes')),
               solutions=info.get('sol_count', info.get('solution_count')), iterations=info.get('iterations'),
               initial_cost=info.get('initial_objective'), scope=info.get('proof_scope'),
               replay=bool((audit.get('periodic_replay') or {}).get('valid')))
    value = info.get('objective')
    if value is not None:
        parts = result.get('cost_components') or {}
        if not (audit.get('valid') and row['replay'] and row['profile']
                and row['profile'] == result.get('economic_profile_hash')
                and close(value, audit.get('objective')) and parts and all(map(finite, parts.values()))
                and close(value, math.fsum(parts.values()))):
            row['status'] = 'RECHECK_FAILED'
            return row
        row.update(audited=True, ub=value, pool=result.get('container_pool_size'),
                   batch_count=result.get('cycle_batch_count'), distance=result.get('total_distance'),
                   e1_trips=len(result['e1_trips']), e2_trips=len(result['e2_trips']),
                   **{'cost_'+key: x for key, x in parts.items()})
    if solver == 'exact' and row['status'] not in ('AUDIT_FAILED', 'ERROR'):
        row['infeasible'] = bool(info.get('proven_infeasible'))
        row['optimal'] = bool(info.get('proven_optimal') and row['audited'] and row['status'] == 'OPTIMAL')
        bound = info.get('bound') if model == 6 else info.get('best_bound')
        if finite(bound) and not row['infeasible'] and row['status'] not in ('INF_OR_UNBD', 'UNBOUNDED'):
            row['lb'] = bound
        if row['optimal'] and not close(row['ub'], row['lb']):
            raise ValueError(f'{case} M{model} inconsistent optimality evidence')
        gap = info.get('native_gap', info.get('gap')) if model == 6 else info.get('mip_gap')
        row['gurobi_gap_pct'] = 100 * gap if row['audited'] and finite(gap) else None
    return row


def quality(exact, alns):
    chosen = [row['ub'] for row in (exact, alns) if row['audited']]
    upper, lower = min(chosen, default=None), exact['lb']
    if chosen and (exact['infeasible'] or
                   (lower is not None and lower > upper and not close(lower, upper))):
        raise ValueError('A feasible solution contradicts the reported proof or lower bound')
    # Preserve the raw bound in runs.csv. Avoid an inverted interval when
    # two audited arithmetic orders differ only by floating point roundoff.
    if lower is not None and upper is not None:
        lower = min(lower, upper)
    deviation = gap = None
    if alns['audited']:
        if exact['optimal'] and exact['ub'] > 0:
            deviation = (0. if close(alns['ub'], exact['ub'])
                         else 100 * (alns['ub'] - exact['ub']) / exact['ub'])
        if lower is not None and alns['ub'] > 0:
            gap = 100 * max(0., alns['ub'] - lower) / alns['ub']
    return dict(case=exact['case'], model=exact['model'], profile=exact['profile'] or alns['profile'],
                exact_status=exact['status'], alns_status=alns['status'], optimal=exact['optimal'],
                exact_ub=exact['ub'], alns_ub=alns['ub'], best_ub=upper, lb=lower,
                deviation_optimum_pct=deviation, alns_bound_gap_pct=gap)


def economics(by_model):
    for a, b in PAIRS:
        if a not in by_model or b not in by_model:
            continue
        x, y = by_model[a], by_model[b]
        if x['profile'] and y['profile'] and x['profile'] != y['profile']:
            raise ValueError('Economic profiles differ')
        def difference(first, second):
            if not finite(first) or not finite(second):
                return None
            return 0. if abs(first - second) < 1e-9 else first - second
        yield dict(case=x['case'], base=a, alternative=b, profile=x['profile'] or y['profile'],
                   exact_plans_saved=difference(x['exact_ub'], y['exact_ub']),
                   alns_plans_saved=difference(x['alns_ub'], y['alns_ub']),
                   best_plans_saved=difference(x['best_ub'], y['best_ub']),
                   savings_lb=difference(x['lb'], y['best_ub']),
                   savings_ub=difference(x['best_ub'], y['lb']),
                   both_optimal=x['optimal'] and y['optimal'])


def load_study(folder, solver):
    plan = read(folder / 'plan.json')
    if plan['solver'] != solver or not plan.get('source_sha256'):
        raise ValueError(f'Expected a {solver} study with a source snapshot')
    records = {}
    for entry in read(folder / 'summary.json'):
        key = entry['case'], entry['model']
        if key in records:
            raise ValueError(f'Duplicate row {key}')
        run = folder / entry['path']
        result = manifest = None
        if entry['status'] != 'ERROR':
            result = read(run / 'result.json')
            manifest = read(run / 'manifest.json')
            if not manifest.get('input_sha256') or not manifest.get('economic_profile_hash'):
                raise ValueError(f'Missing input or pricing provenance {key}')
        records[key] = (measure(*key, solver, plan, result, manifest or {}, entry['status']), manifest)
    expected = {(j['base_case_id'], j['model']) for j in plan['jobs']}
    if set(records) != expected or len(records) != len(plan['jobs']):
        raise ValueError('Incomplete study or duplicate jobs. Keep errors in the summary.')
    return plan, records


def write_csv(path, rows):
    headers = list(dict.fromkeys(k for row in rows for k in row))
    with path.open('x', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, headers)
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    for option in ('exact', 'alns', 'output'):
        parser.add_argument('--'+option, type=Path, required=True)
    args = parser.parse_args(argv)
    first, exact = load_study(args.exact, 'exact')
    second, alns = load_study(args.alns, 'alns')
    for key in ('source_sha256', 'seed', 'seconds_per_case', 'fixed_work_window', 'jobs'):
        if first[key] != second[key]:
            raise ValueError(f'Cannot pair different {key}')
    runs, pairs, by_case = [], [], {}
    for key in sorted(exact):
        left, a = exact[key]
        right, b = alns[key]
        if a and b:
            for field in ('input_sha256', 'economic_profile_hash', 'fleet', 'policy',
                          'options', 'calendar_config', 'joint_batch_options'):
                if a.get(field) != b.get(field):
                    raise ValueError(f'{key} different {field}')
        runs.extend((left, right))
        pair = quality(left, right)
        pairs.append(pair)
        by_case.setdefault(key[0], {})[key[1]] = pair
    savings = [row for models in by_case.values() for row in economics(models)]
    args.output.mkdir(exist_ok=False, parents=True)
    write_csv(args.output / 'runs.csv', runs)
    write_csv(args.output / 'quality.csv', pairs)
    if savings:
        write_csv(args.output / 'economics.csv', savings)
    (args.output / 'comparison.json').write_text(json.dumps(
        dict(exact=str(args.exact), alns=str(args.alns), runs=runs, quality=pairs,
             economics=savings), indent=2, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    print(f'{len(runs)} runs, {len(pairs)} solver pairs, {len(savings)} policy comparisons')


if __name__ == '__main__':
    main()
