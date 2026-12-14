"""Replay paired Jakarta cold starts and separate pool, time and model effects."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from experiments.runs.run_jakarta_pool import ROOT
from models.common.cycle import load_instance
from models.common.cycle.audit import audit_solution
from models.common.no_batch import audit_solution as audit6, load_instance as load6
from models.common.period_cost import same_period_cost
from tools.configuration.loader import load_routing_case


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def check(ok, message):
    if not ok:
        raise ValueError(message)


@lru_cache(None)
def digest(path):
    return sha256(path.read_bytes()).hexdigest()


@lru_cache(None)
def instance(file, model, cap):
    cfg, fleet = load_routing_case(ROOT / 'data/jakarta' / file, model=model, use_pool_config=False)
    key = 'no_batch_options' if model == 6 else 'joint_batch_options'
    cfg[key] = {**cfg.get(key, {}), 'pool_max': cap}
    return (load6 if model == 6 else load_instance)(cfg, fleet)


def inventory_peak(issues, releases, demand):
    """Minimum distinct boxes for a schedule. Simultaneous releases are usable."""
    deltas = Counter()
    for tick, count in issues:
        deltas[tick] += count
    for tick, count in releases:
        deltas[tick] -= count
    outstanding = peak = 0
    for tick in sorted(deltas):
        outstanding += deltas[tick]
        check(outstanding >= 0, 'More returns than issues')
        peak = max(peak, outstanding)
    check(outstanding == 0 and sum(n for _, n in issues) == demand, 'Unbalanced inventory')
    return peak


def replay(problem, solution):
    if problem.model_number == 6:
        audit = audit6(problem, solution)
    else:
        audit = audit_solution(problem, solution)
    check(audit['valid'] and audit['periodic_replay']['valid']
          and audit['periodic_replay']['cycles'] == 2, f"Replay failed {audit['errors'][:2]}")
    q = problem.total
    balance = audit['container_balance']
    check(balance['issued'] == balance['returned_to_depot'] == q, 'Incomplete custody chain')
    if problem.model_number == 6:
        issues, releases = [], []
        for t in solution['e1_trips']:
            units = Counter()
            for event in t['events']:
                units[event['kind']] += len(event['order_ids'])
            issues.append((t['loading_start'], units['d']))
            releases.append((t['return_complete'] + problem.operating_policy.cleaning_duration, units['p']))
    else:
        issues = [(r['time'], r['demand']) for r in audit['clean_stock']]
        releases = [(r['clean_ready'], r['quantity']) for r in audit['depot_releases']]
    n = inventory_peak(issues, releases, q)
    check(0 < n == audit['minimum_pool_for_schedule'] == solution['container_pool_size']
          <= problem.pool_max, 'Declared and required stock differ')
    cost = audit['cost']
    check(cost['currency'] == 'CNY' and same_period_cost(solution['cost'], cost)
          and cost['components'] == solution['cost_components']
          and abs(cost['total'] - solution['info']['objective']) < 1e-8
          and solution['economic_profile_hash'] == problem.cost_profile.hash, 'Cost mismatch')
    return audit


def verify_run(raw, job, iterations):
    folder = raw / job['path']
    manifest = read(folder / 'manifest.json')
    solution = read(folder / 'result.json')
    cfg, info = manifest['config'], solution['info']
    m, q, cap = job['model'], job['orders'], job['cap']
    options = cfg['no_batch_options' if m == 6 else 'joint_batch_options']
    check(cfg['base_case_id'] == job['case'] and solution['model'] == cfg['model'] == m
          and cfg['solver'] == solution['solver'] == 'alns'
          and options['pool_max'] == cap == (q * job['pct'] + 99) // 100
          and cfg['seed'] == job['seed'] == info['seed']
          and cfg['alns_time'] == job['seconds'] and cfg['alns_iter'] == iterations
          and info['iterations'] < iterations, 'Job, seed or budget mismatch')
    check('initial_joint_result' not in cfg and info.get('initial_incumbent_cost') is None
          and 'warm_start_objective' not in info and not (folder / 'initial_result.json').exists(),
          'Unexpected warm start')
    check(not info['proven_optimal'] and not info['proven_infeasible']
          and not info.get('audit_failure_count'), 'Unexpected proof or audit failure')
    for name, expected in manifest['source_sha256'].items():
        check(digest(ROOT / name) == expected, f'Source mismatch {name}')
    for name, expected in manifest['input_sha256'].items():
        part = name.replace('\\', '/').rsplit('/data/jakarta/', 1)
        check(len(part) == 2 and digest(ROOT / 'data/jakarta' / part[1]) == expected,
              f'Input mismatch {name}')
    copies = Counter(digest(f) for f in (folder / 'inputs').iterdir() if f.is_file())
    check(copies == Counter(manifest['input_sha256'].values()), 'Frozen inputs differ from manifest')
    p = instance(job['file'], m, cap)
    check(p.total == q and p.pool_max == cap and manifest['economic_profile_hash'] == p.cost_profile.hash,
          'Inconsistent profile, pool or demand')
    timing = ('cycle_start', 'cycle_end', 'repeat_interval', 'time_tick_seconds', 'cleaning_duration',
              'e1_load_time', 'e2_dispatch_prep_time', 'depot_return_unload_time', 'e2_return_unload_time',
              'e1_turnaround_time', 'e2_turnaround_time', 'e2_max_trips_per_vehicle')
    check(all(manifest['policy'][k] == getattr(p.operating_policy, k) for k in timing),
          'Saved policy differs from the replay instance')
    saved_sites = (manifest['order_satellites'] if m == 6 else
                   {o['id']: o['satellite'] for o in manifest['converted_orders']})
    check(saved_sites == {o.id: o.satellite for o in p.orders}, 'Satellite assignment mismatch')
    comparable = (sorted(manifest['input_sha256'].values()), manifest['economic_profile_hash'],
                  {k: v for k, v in manifest['fleet'].items() if k != 'operating_policy'},
                  tuple(manifest['policy'][key] for key in timing),
                  {o.id: (o.satellite, o.delivery_window, o.pickup_window, o.release_time, o.goods_weight,
                          o.service_time, o.min_use_time) for o in p.orders})
    row = dict(case=job['case'], orders=q, seed=job['seed'], seconds=job['seconds'],
               cap_pct=job['pct'], cap=cap, model=m, status=info['status'],
               runtime_s=info['runtime'], iterations=info['iterations'])
    if m == 6:
        history = info['incumbent_history']
        check(info['objective_mode'] == 'total_cost' and bool(history) == (info['status'] == 'FEASIBLE'),
              'Inconsistent M6 incumbent history')
        if history:
            check(abs(history[-1]['objective'] - info['objective']) < 1e-8
                  and all(a['seconds'] <= b['seconds'] and a['objective'] >= b['objective'] - 1e-8
                          for a, b in zip(history, history[1:])), 'Invalid M6 incumbent trace')
            row.update(m6_initial_cny=info.get('initial_objective'), m6_initial_e1_trips=info.get('initial_e1_trips'),
                       m6_first_feasible_s=history[0]['seconds'],
                       m6_last_improvement_s=history[-1]['seconds'])
            if job['seconds'] > 5:
                # A point on the same long run, separate from the independent 5s cold start.
                row['m6_trace_at_5s_cny'] = next((h['objective'] for h in reversed(history)
                                                  if h['seconds'] <= 5), None)
    if info['status'] != 'FEASIBLE':
        check(info['status'] in ('HEURISTIC_NO_SOLUTION', 'NO_SOLUTION_FOUND')
              and info.get('objective') is None and not (solution.get('audit') or {}).get('valid'),
              f"Unrecognized outcome {info['status']}")
        return row, comparable
    a = replay(p, solution)
    n = a['minimum_pool_for_schedule']
    cost = a['cost']
    row.update(two_cycles=True, pool=n, repeat_uses=q - n, reuse_pct=100 * (q - n) / q,
               uses_per_box=q / n, cost_cny=cost['total'], cny_per_order=cost['total'] / q,
               initial_investment_cny=cost['initial_pool_investment'], K=solution.get('cycle_batch_count'),
               delivery_batches=solution.get('delivery_batch_count'))
    for layer in ('e1', 'e2'):
        row[layer + '_trips'] = a[layer + '_trip_count']
        row[layer + '_vehicles'] = a[layer + '_vehicle_count']
        row[layer + '_km'] = a['distances'][layer]
        row[layer + '_minutes'] = a['time_metrics']['working_minutes'][layer]
    row.update({k + '_cny': v for k, v in cost['components'].items()})
    return row, comparable


def verified_runs(raw, plan):
    check(plan['jobs'], 'Empty design')
    digest.cache_clear()
    instance.cache_clear()
    signatures, rows, seen = {}, [], set()
    for job in plan['jobs']:
        try:
            row, key = verify_run(raw, job, plan['iterations'])
            check(signatures.setdefault(row['case'], key) == key, 'Physical inputs differ')
        except (KeyError, ValueError, OSError) as exc:
            raise ValueError(f"{job['path']} — {exc}") from exc
        k = (row['case'], row['seed'], row['seconds'], row['cap_pct'], row['model'])
        check(k not in seen, f'Duplicate run {k}')
        seen.add(k)
        rows.append(row)
    sizes = [len({r[k] for r in rows}) for k in ('case', 'seed', 'seconds', 'cap_pct')]
    check(len(rows) == 2 * sizes[0] * sizes[1] * sizes[2] * sizes[3], 'Incomplete design')
    return rows


def middle(values):
    present = [v for v in values if v is not None]
    return median(present) if present else None


def change(base, new):
    return (new / base - 1) * 100 if base and new is not None else None


def comparisons(runs):
    """Keep missing outcomes in the denominator, never turn them into zero cost."""
    index = {(r['case'], r['seed'], r['seconds'], r['cap_pct'], r['model']): r for r in runs}
    pairs, effects = [], []
    for (case, seed, seconds, pct, m), r in index.items():
        key = dict(case=case, orders=r['orders'], seed=seed, seconds=seconds, cap_pct=pct, cap=r['cap'])
        if m == 5:
            other = index[case, seed, seconds, pct, 6]
            pair = key.copy()
            for model, result in [('m5', r), ('m6', other)]:
                for field in ('status', 'pool', 'reuse_pct', 'cost_cny'):
                    pair[model + '_' + field] = result.get(field)
            diff = change(r.get('cost_cny'), other.get('cost_cny'))
            pair['m6_saving_pct'] = -diff if diff is not None else None
            pairs.append(pair)
        base = index.get((case, seed, seconds, 100, m))
        if not base or 'pool' not in base or 'pool' not in r:
            continue
        saved = base['pool'] - r['pool']
        delta = r['cost_cny'] - base['cost_cny']
        work = sum(r[k] - base[k] for k in ('e1_work_cny', 'e2_work_cny'))
        effects.append(dict(**key, model=m, base_pool=base['pool'], pool=r['pool'], boxes_saved=saved,
                            reuse_pct=r['reuse_pct'], reuse_delta_pp=r['reuse_pct'] - base['reuse_pct'],
                            base_cny=base['cost_cny'], cost_cny=r['cost_cny'], daily_delta_cny=delta,
                            daily_change_pct=change(base['cost_cny'], r['cost_cny']),
                            extra_work_cny=work, daily_delta_per_box_saved=delta / saved if saved > 0 else None,
                            investment_saved_cny=base['initial_investment_cny'] - r['initial_investment_cny']))
    return pairs, effects


def strata(records, *fields):
    groups = defaultdict(list)
    for r in records:
        for q in ('all', r['orders']):
            groups[(q, *(r[f] for f in fields))].append(r)
    for (q, *values), group in groups.items():
        yield dict(orders=q, **dict(zip(fields, values))), group


def summarize(pairs, effects):
    """Rates on all feasible schedules, own baseline changes and common-pair savings."""
    within = {(k['orders'], k['seconds'], k['cap_pct'], k['model']): v
              for k, v in strata(effects, 'seconds', 'cap_pct', 'model')}
    for k, rows in strata(pairs, 'seconds', 'cap_pct'):
        deltas = [r['m6_saving_pct'] for r in rows if r['m6_saving_pct'] is not None]
        same_pool = [r['m6_saving_pct'] for r in rows if r['m6_saving_pct'] is not None
                     and r['m5_pool'] == r['m6_pool']]
        wins = sum(d > 1e-7 for d in deltas)
        losses = sum(d < -1e-7 for d in deltas)
        row = dict(**k, trials=len(rows), both=len(deltas), m6_wins=wins, ties=len(deltas)-wins-losses,
                   m5_wins=losses, median_m6_saving_pct=middle(deltas),
                   same_pool_pairs=len(same_pool), same_pool_m6_wins=sum(d > 1e-7 for d in same_pool),
                   same_pool_median_m6_saving_pct=middle(same_pool))
        for m in (5, 6):
            prefix = f'm{m}_'
            found = [r for r in rows if r[prefix + 'cost_cny'] is not None]
            matched = within.get((k['orders'], k['seconds'], k['cap_pct'], m), [])
            row[prefix + 'found'] = len(found)
            row[prefix + 'below_cap'] = sum(r[prefix + 'pool'] < r['cap'] for r in found)
            row[prefix + 'median_pool'] = middle(r[prefix + 'pool'] for r in found)
            row[prefix + 'median_reuse_pct'] = middle(r[prefix + 'reuse_pct'] for r in found)
            row[prefix + 'matched_to_100'] = len(matched)
            row[prefix + 'median_change_vs_100_pct'] = middle(r['daily_change_pct'] for r in matched)
            row[prefix + 'median_daily_delta_per_box_saved'] = middle(
                r['daily_delta_per_box_saved'] for r in matched)
        yield row


def time_effects(pairs):
    """Within-seed changes for each longer budget relative to the shortest one."""
    budgets = sorted({r['seconds'] for r in pairs})
    for k, group in strata(pairs, 'cap_pct'):
        index = {(r['case'], r['seed'], r['seconds']): r for r in group}
        for seconds in budgets[1:]:
            matched = [(index[c, seed, budgets[0]], r) for (c, seed, t), r in index.items() if t == seconds]
            row = dict(**k, short_s=budgets[0], long_s=seconds, trials=len(matched))
            consistent = [(a, b) for a, b in matched if a['m6_saving_pct'] is not None
                          and b['m6_saving_pct'] is not None]
            row.update(common_four=len(consistent),
                       short_median_m6_saving_pct=middle(a['m6_saving_pct'] for a, _ in consistent),
                       long_median_m6_saving_pct=middle(b['m6_saving_pct'] for _, b in consistent))
            for m in ('m5', 'm6'):
                cost = m + '_cost_cny'
                row[m + '_common_four_change_pct'] = middle(change(a[cost], b[cost]) for a, b in consistent)
                diffs = [change(a[cost], b[cost]) for a, b in matched
                         if a[cost] is not None and b[cost] is not None]
                row[m + '_both'] = len(diffs)
                row[m + '_found_only_long'] = sum(a[cost] is None and b[cost] is not None for a, b in matched)
                row[m + '_found_only_short'] = sum(a[cost] is not None and b[cost] is None for a, b in matched)
                row[m + '_cheaper_long'] = sum(d < -1e-7 for d in diffs)
                row[m + '_costlier_long'] = sum(d > 1e-7 for d in diffs)
                row[m + '_median_change_pct'] = middle(diffs)
            yield row


def fixed_panel(runs, effects):
    """Hold cases and seeds fixed across *all* caps and budgets within a model."""
    complete = {(r['case'], r['seed'], r['model']) for r in runs}
    complete.difference_update((r['case'], r['seed'], r['model']) for r in runs if 'pool' not in r)
    for key, rows in strata(effects, 'model', 'seconds', 'cap_pct'):
        group = [r for r in rows if (r['case'], r['seed'], r['model']) in complete]
        yield dict(**key, n=len(group), cases=len({r['case'] for r in group}),
                   median_reuse_pct=middle(r['reuse_pct'] for r in group),
                   median_uses_per_box=middle(r['orders']/r['pool'] for r in group),
                   median_cny_per_order=middle(r['cost_cny']/r['orders'] for r in group),
                   median_daily_change_pct=middle(r['daily_change_pct'] for r in group),
                   median_daily_delta_cny=middle(r['daily_delta_cny'] for r in group),
                   sum_daily_delta_cny=sum(r['daily_delta_cny'] for r in group) if group else None,
                   sum_extra_work_cny=sum(r['extra_work_cny'] for r in group) if group else None,
                   median_daily_delta_per_box_saved=middle(r['daily_delta_per_box_saved'] for r in group),
                   median_investment_saved_cny=middle(r['investment_saved_cny'] for r in group))


def best_compatible(raw, plan, runs):
    """Keep direct runs separate from the re-audited envelope across all compatible limits."""
    sources = {(r['case'], r['seed'], r['seconds'], r['cap_pct'], r['model']): j
               for r, j in zip(runs, plan['jobs'])}
    by_case = defaultdict(list)
    for r in runs:
        by_case[r['case'], r['seconds'], r['model']].append(r)
    for (case, seconds, m), rows in by_case.items():
        for pct, cap in sorted({(r['cap_pct'], r['cap']) for r in rows}, reverse=True):
            attempted = [r for r in rows if r['cap_pct'] == pct]
            direct = [r for r in attempted if 'pool' in r]
            eligible = [r for r in rows if 'pool' in r and r['pool'] <= cap]
            record = dict(case=case, orders=rows[0]['orders'], seconds=seconds, model=m, cap_pct=pct, cap=cap,
                          trials=len(attempted), found=len(direct),
                          compatible_solutions=len(eligible))
            if direct:
                best = min(direct, key=lambda r: r['cost_cny'])
                record.update(direct_seed=best['seed'], direct_pool=best['pool'], direct_cost_cny=best['cost_cny'])
            if eligible:
                winner = min(eligible, key=lambda r: r['cost_cny'])
                job = sources[case, winner['seed'], seconds, winner['cap_pct'], m]
                replay(instance(job['file'], m, cap), read(raw / job['path'] / 'result.json'))
                record.update(source_seed=winner['seed'], source_cap_pct=winner['cap_pct'],
                              pool=winner['pool'], reuse_pct=winner['reuse_pct'], cost_cny=winner['cost_cny'])
            yield record


def write(path, rows):
    rows = list(rows)
    if not rows:
        return
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open('x', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fields, lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('raw', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    out = args.output
    if out.exists() and any(out.iterdir()):
        parser.error('Use a new or empty output directory')
    plan = read(args.raw / 'plan.json')
    runs = verified_runs(args.raw, plan)
    pairs, effects = comparisons(runs)
    best = list(best_compatible(args.raw, plan, runs))
    out.mkdir(parents=True, exist_ok=True)
    write(out / 'runs.csv', runs)
    write(out / 'paired.csv', pairs)
    write(out / 'pool_effects.csv', effects)
    write(out / 'summary.csv', summarize(pairs, effects))
    write(out / 'time_effects.csv', time_effects(pairs))
    write(out / 'fixed_panel.csv', fixed_panel(runs, effects))
    write(out / 'best_compatible.csv', best)
    print(f"Verified {len(runs)} runs, {sum('pool' in r for r in runs)} feasible, {len(pairs)} pairs")


if __name__ == '__main__':
    main()
