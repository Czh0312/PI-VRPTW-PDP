"""Compare tight-pool cold starts on identical case, seed, stock and time limits."""
import argparse
from collections import Counter, defaultdict
import csv
from pathlib import Path

from .jakarta_pool import check, middle, read, verified_runs, write


def key(r):
    return (r['case'], *(int(r[k]) for k in ('orders', 'seed', 'seconds', 'cap_pct', 'cap')))


def recorded_m6(files, wanted):
    """Accept only the audited M6 rows matching the current design."""
    index = {}
    for path in files:
        with path.open(encoding='utf-8') as source:
            for r in csv.DictReader(source):
                k = key(r)
                if int(r['model']) != 6 or k not in wanted:
                    continue
                check(k not in index, f'Duplicate archived result {k}')
                check(r['status'] in ('FEASIBLE', 'NO_SOLUTION_FOUND')
                      and bool(r['cost_cny']) == (r['status'] == 'FEASIBLE')
                      and (not r['cost_cny'] or (r['two_cycles'] == 'True' and 0 < int(r['pool']) <= k[-1])),
                      f'Unexpected archived status, stock or cost {k}')
                index[k] = r
    check(index.keys() == wanted, f'Missing archived results {wanted - index.keys()}')
    return index


def savings(base, new):
    if not base or not new:
        return None
    return 100 * (1 - float(new) / float(base))


def compare(runs, before, intermediate=None):
    lookup = {(key(r), r['model']): r for r in runs}
    check(len(lookup) == len(runs) == 2 * len(before), 'Incomplete paired results')
    for k, old in before.items():
        case, orders, seed, seconds, pct, cap = k
        row = dict(case=case, orders=orders, seed=seed, seconds=seconds, cap_pct=pct, cap=cap)
        variants = dict(before=old, m5=lookup[k, 5], m6=lookup[k, 6])
        if intermediate is not None:
            variants['intermediate'] = intermediate[k]
        for label, result in variants.items():
            row[label + '_status'] = result['status']
            for field in ('pool', 'e1_trips', 'cost_cny', 'runtime_s', 'm6_initial_e1_trips', 'm6_initial_cny'):
                if label == 'm5' and field.startswith('m6_'):
                    continue
                value = result.get(field)
                convert = int if field == 'pool' or field.endswith('trips') else float
                row[label + '_' + field.removeprefix('m6_')] = convert(value) if value not in ('', None) else None
            if label != 'm6':
                row['saving_vs_' + label + '_pct'] = savings(result.get('cost_cny'), variants['m6'].get('cost_cny'))
        yield row


def summary(pairs):
    groups = defaultdict(list)
    for row in pairs:
        groups[row['orders'], row['cap'], row['seconds']].append(row)
    for (orders, cap, seconds), group in groups.items():
        record = dict(orders=orders, cap=cap, seconds=seconds, trials=len(group))
        for model in ('before', 'intermediate', 'm5', 'm6'):
            if model + '_status' not in group[0]:
                continue
            found = [r for r in group if r[model + '_status'] == 'FEASIBLE']
            record[model + '_found'] = len(found)
            if model != 'm5':
                record[model + '_initial_found'] = sum(r[model + '_initial_cny'] is not None for r in found)
            for field in ('pool', 'cost_cny', 'e1_trips', 'initial_cny', 'initial_e1_trips'):
                name = model + '_' + field
                if name in group[0]:
                    record['median_' + name] = middle(r[name] for r in found)
            if model == 'm6':
                continue
            field = 'saving_vs_' + model + '_pct'
            both = [r for r in group if r[field] is not None]
            same = [r for r in both if r[model + '_pool'] == r['m6_pool']]
            record['paired_with_' + model] = len(both)
            record['wins_vs_' + model] = sum(r[field] > 1e-7 for r in both)
            record['losses_vs_' + model] = sum(r[field] < -1e-7 for r in both)
            record['median_' + field] = middle(r[field] for r in both)
            record['same_pool_with_' + model] = len(same)
            record['same_pool_median_' + field] = middle(r[field] for r in same)
        yield record


def clean_events(raw, job, row):
    """Reconstruct the depot stock from E1 actions and check the saved ledger."""
    folder = raw / job['path']
    solution = read(folder / 'result.json')
    policy = read(folder / 'manifest.json')['policy']
    issues, cleaned = Counter(), Counter()
    for trip in solution['e1_trips']:
        for e in trip['events']:
            if e['kind'] == 'd':
                issues[trip['loading_start']] += len(e['order_ids'])
            else:
                cleaned[trip['return_complete'] + policy['cleaning_duration']] += len(e['order_ids'])
    ledger = {e['time']: e['states']['clean'] for e in solution['audit']['container_ledger']}
    stock = row['pool']
    for t in sorted(issues.keys() | cleaned.keys()):
        earlier = stock
        stock += cleaned[t] - issues[t]
        check(0 <= stock == ledger[t], f"Depot stock mismatch at {job['path']} tick {t}")
        yield dict(case=row['case'], orders=row['orders'], cap=row['cap'], seed=row['seed'],
                   seconds=row['seconds'], tick=t, seconds_since_midnight=t * policy['time_tick_seconds'],
                   clean_before=earlier, cleaned=cleaned[t], issued=issues[t], clean_after=stock)
    check(stock == row['pool'] and sum(issues.values()) == sum(cleaned.values()) == row['orders'],
          f"Unbalanced stock at {job['path']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('raw', type=Path, nargs='+')
    parser.add_argument('--reference', type=Path, nargs='+', required=True, help='Earlier audited runs.csv files')
    parser.add_argument('--intermediate', type=Path, nargs='+', help='Optional ablation runs.csv files')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('Use a new or empty output directory')
    runs, events = [], []
    for raw in args.raw:
        plan = read(raw / 'plan.json')
        rows = verified_runs(raw, plan)
        for job, r in zip(plan['jobs'], rows):
            if r['model'] == 6 and 'pool' in r:
                events.extend(clean_events(raw, job, r))
        runs.extend(rows)
    wanted = {key(r) for r in runs}
    reference = recorded_m6(args.reference, wanted)
    intermediate = recorded_m6(args.intermediate, wanted) if args.intermediate else None
    pairs = list(compare(runs, reference, intermediate))
    args.output.mkdir(parents=True, exist_ok=True)
    write(args.output / 'runs.csv', runs)
    write(args.output / 'paired.csv', pairs)
    write(args.output / 'summary.csv', summary(pairs))
    write(args.output / 'clean_events.csv', events)
    print(f"Verified {len(runs)} runs, {sum('pool' in r for r in runs)} feasible, "
          f"{len(pairs)} comparisons and {len(events)} stock events")


if __name__ == '__main__':
    main()
