"""Independently replay paired policy trials. Do not re-optimize or replace raw outcomes."""
import argparse
from collections import Counter, defaultdict
import json
from math import isfinite
from pathlib import Path
from statistics import mean, median
from zipfile import ZipFile

from models.common.cycle.assignment import input_assignment, validate_assignment
from tools.data.build_current_benchmark import digest, read, write
from .common import BOX, DATA, EPS, PROFILE, check_profile, table_csv
from .phase4 import SIZES, check
from .phase5 import CAPS, ITERATIONS, POLICIES, SECONDS, SEEDS, no_reissue_ledger, paths, scenario
from .phase5_bounds import policy_bounds

BASELINES = POLICIES[:2]


def check_result(p, r, seed, limit):
    i = r['info']
    if (r['model'] != 6 or i['method'] != 'alns' or i['seed'] != seed or i['restricted_trip_domain']
            or i['objective_mode'] != p.objective_mode or i['free_assignment'] != p.free_assignment
            or i['pool_max'] != p.pool_max or i['proven_optimal'] or i['proven_infeasible']
            or not 0 <= i['iterations'] <= limit or not 0 < i['runtime'] < float('inf')
            or (r['feasible'] and i['status'] != 'FEASIBLE')):
        raise ValueError(f'Invalid ALNS result: {seed}/{p.pool_max}')
    check(p, r)


def load_block(archive, path, p, seed, sensitivity=False):
    item = json.loads(archive.read(f'{path.stem}_{seed}.json'))
    fraction = .75 if sensitivity else .5
    if (item['case'] != path.stem or item['size'] != p.total or item['sha256'] != digest(path)
            or item['profile'] != PROFILE.hash or item['seed'] != seed or item['seconds'] != SECONDS
            or item.get('fraction', .5) != fraction or set(item['runs']) != set(map(str, CAPS))):
        raise ValueError(f'Unexpected trial: {path.stem}/{seed}')
    first = item['first']
    q = p.with_options(pool_max=p.total, objective='transport')
    r = first['result']
    check_result(q, r, seed, ITERATIONS//2)
    if (not r['feasible'] or first['no_reissue'] != no_reissue_ledger(q, r)
            or not r['info']['runtime'] <= first['wall'] < SECONDS or not 0 < first['cpu'] <= first['wall']+.01):
        raise ValueError('Invalid transport-only baseline')
    return item


def verified_run(p, method, entry, seed, first=None):
    if method not in POLICIES or entry['policy'] != method or (method == 'sequential') != bool(first):
        raise ValueError('Incorrect policy')
    r = entry['result']
    target = p
    charge = first['wall'] if first else 0.
    limit = ITERATIONS - (first['result']['info']['iterations'] if first else 0)
    if method != 'joint':
        mapping = first['result']['assignment'] if first else input_assignment(p)
        if r['assignment'] != mapping:
            raise ValueError('Assignment changed during locked scheduling')
        target = p.assigned(mapping)
    check_result(target, r, seed, limit)
    if (entry['first_seconds'] != charge or entry['iteration_limit'] != limit
            or not 0 < entry['solver_seconds'] <= SECONDS-charge+EPS
            or not charge + r['info']['runtime'] <= entry['wall'] < float('inf')
            or not 0 < entry['cpu'] <= entry['wall']+.01
            or (entry['locked_seed'] == 'transport' and
                (not first or first['result']['container_pool_size'] > p.pool_max))):
        raise ValueError('Invalid time, iteration or warm-start accounting')
    if r['feasible']:
        validate_assignment(p, r['assignment'])
    return r


def paired_row(name, p, pct, seed, entries, first, free, locked):
    t = first['result']['info']
    row = dict(case=name, size=p.total, cap_pct=pct, cap=p.pool_max, seed=seed,
               transport_first=t['objective'], transport_floor=free['transport'], first_seconds=first['wall'],
               first_supply=t['supply_evaluations'], first_distinct_boxes=p.total,
               staged_starter=entries['sequential']['locked_seed'], lower=free['total_cost'])
    if row['transport_first'] + EPS < row['transport_floor']:
        raise ValueError('First-stage transport bound exceeds achieved cost')
    for method in POLICIES:
        e = entries[method]
        r = verified_run(p, method, e, seed, first if method == 'sequential' else None)
        i = r['info']
        row.update({method+'_status': i['status'], method+'_wall': e['wall'], method+'_cpu': e['cpu'],
                    method+'_iterations': i['iterations'] + (t['iterations'] if method == 'sequential' else 0),
                    method: i.get('objective'), method+'_pool': r.get('container_pool_size'),
                    method+'_sites': len(set(r['assignment'].values())) if r['feasible'] else None,
                    method+'_e1': r.get('cost_components', {}).get('e1_distance'),
                    method+'_e2': r.get('cost_components', {}).get('e2_distance'),
                    method+'_locked_lb': None, method+'_mapping': None})
        if r['feasible']:
            row[method+'_mapping'] = tuple(r['assignment'][o.customer] for o in p.orders)
            row[method+'_locked_lb'] = locked(r['assignment'])
            if not isfinite(row[method]) or row[method]+EPS < row[method+'_locked_lb']:
                raise ValueError(f'Invalid lower bound: {name}/{seed}/{pct}/{method}')
    for method in BASELINES:
        gain = moved = strict = None
        if row[method] is not None and row['joint'] is not None:
            gain = row[method] - row['joint']
            moved = sum(i != j for i, j in zip(row[method+'_mapping'], row['joint_mapping']))
            strict = row['joint']+EPS < row[method+'_locked_lb']
            delta = sum(row[method+k] - row['joint'+k] for k in ('_e1', '_e2'))
            if abs(gain - delta - BOX*(row[method+'_pool']-row['joint_pool'])) > EPS:
                raise ValueError(f'Unbalanced cost: {name}/{method}')
        row.update({method+'_saving': gain, method+'_moved': moved, method+'_strict': strict})
    return row


def share_schedules(rows):
    """Post hoc comparison only. Give identical maps the same best audited schedule."""
    by_map = defaultdict(list)
    for r in rows:
        for method in POLICIES:
            if r[method] is not None:
                by_map[r[method+'_mapping']].append(r[method])
    for r in rows:
        for method in POLICIES:
            costs = by_map.get(r[method+'_mapping'])
            r[method+'_shared'] = min(costs) if costs else None
            r[method+'_mapping'] = '|'.join(r[method+'_mapping'] or ())


def summarize(rows):
    """Use the same three-way complete blocks for means, report misses separately."""
    group = [r for r in rows if all(r[k] is not None for k in POLICIES)]
    out = dict(size=rows[0]['size'], cap_pct=rows[0]['cap_pct'], cap=rows[0]['cap'],
               attempts=len(rows), complete=len(group))
    for method in POLICIES:
        out[method+'_found'] = sum(r[method] is not None for r in rows)
        for suffix in ('', '_pool', '_e1', '_e2', '_sites', '_shared'):
            field = method+suffix
            out[field] = mean(r[field] for r in group) if group else None
    out['first_saving_pct'] = 100*(1-out['sequential']/out['fixed']) if group else None
    out['joint_closed'] = sum(abs(r['joint']-r['lower']) <= EPS for r in group)
    for k in BASELINES:
        gains = [r[k+'_saving'] for r in group]
        wins, losses = sum(v > EPS for v in gains), sum(v < -EPS for v in gains)
        out.update({k+'_gain': mean(gains) if group else None,
                    k+'_gain_pct': 100*mean(gains)/out[k] if group else None,
                    k+'_shared_gain_pct': 100*(1-out['joint_shared']/out[k+'_shared']) if group else None,
                    k+'_median_pct': median(100*r[k+'_saving']/r[k] for r in group) if group else None,
                    k+'_wins': wins, k+'_ties': len(gains)-wins-losses, k+'_losses': losses,
                    k+'_changed': sum(r[k+'_moved'] > 0 for r in group),
                    k+'_strict': sum(r[k+'_strict'] for r in group)})
    return out


def case_rows(archive, path, sensitivity=None):
    p = scenario(path)
    blocks = [load_block(archive, path, p, s) for s in SEEDS]
    extra = [load_block(sensitivity, path, p, s, True) for s in SEEDS] if sensitivity and p.total == 50 else []
    for pct in CAPS:
        target = p.with_options(pool_max=(p.total*pct+99)//100)
        free, locked = policy_bounds(target)
        for split, source in (('main', blocks), ('sensitivity', extra)):
            if not source:
                continue
            rows = []
            for b, item in zip(blocks, source):
                entries = b['runs'][str(pct)].copy()
                if set(entries) != set(POLICIES):
                    raise ValueError('Missing policy')
                if split == 'sensitivity':
                    # Keep the original fixed and joint trials for the paired diagnostic.
                    entries['sequential'] = item['runs'][str(pct)]
                rows.append(paired_row(path.stem, target, pct, item['seed'], entries, item['first'], free, locked))
            share_schedules(rows)
            yield split, rows


def tables(folder, rows, prefix):
    by_case, by_cell, by_seed = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in rows:
        by_case[r['case'], r['cap_pct']].append(r)
        by_cell[r['size'], r['cap_pct']].append(r)
        by_seed[r['size'], r['cap_pct'], r['seed']].append(r)
    cases = [dict(case=name, **summarize(group)) for (name, _), group in by_case.items()]
    cells = []
    for group in by_cell.values():
        cell = summarize(group)
        # Treat the hub as the sampling unit. These are descriptive checks,
        # not confidence intervals over independent orders or seeds.
        omitted = {name: summarize([r for r in group if r['case'] != name])['sequential_gain_pct']
                   for name in sorted({r['case'] for r in group})}
        valid = {k: v for k, v in omitted.items() if v is not None}
        within = [r for r in group if all(r[k+'_wall'] <= SECONDS+.1 for k in POLICIES)]
        cell.update(leave_one_out_min=min(valid.values(), default=None),
                    leave_one_out_max=max(valid.values(), default=None),
                    min_when_omitting=min(valid, key=valid.get, default=None),
                    pairs_within_100ms=len(within),
                    gain_within_100ms=summarize(within)['sequential_gain_pct'] if within else None)
        cells.append(cell)
    seeds = [dict(seed=seed, **summarize(group)) for (_, _, seed), group in by_seed.items()]
    for label, data in [('paired', rows), ('cases', cases), ('seeds', seeds), ('summary', cells)]:
        table_csv(folder / f'{prefix}{label}.csv', data)
    for r in cells:
        print(prefix or 'main', r['size'], r['cap'], r['complete'],
              *(round(r[k], 3) if r[k] is not None else '-' for k in
                (*POLICIES, 'fixed_gain_pct', 'sequential_gain_pct', 'sequential_shared_gain_pct')),
              *(r['sequential_'+k] for k in ('wins', 'ties', 'losses', 'changed', 'strict')))


def verify(folder):
    check_profile()
    settings = read(folder/'settings.json')
    if (settings['seconds'] != SECONDS or settings['iterations'] != ITERATIONS or settings['workers'] < 1
            or settings['policies'] != list(POLICIES) or settings['seeds'] != list(SEEDS)
            or settings['caps'] != list(CAPS) or settings['design'] != digest(DATA/'design.json')
            or settings['profile'] != PROFILE.hash):
        raise ValueError('Settings differ from the paired design')
    sources = [path for size in SIZES for path in paths(size)]
    if len(sources) != 15:
        raise ValueError('Expected 15 Jakarta cases')
    hashes = {k: digest(folder/k) for k in ('settings.json', 'solutions.zip', 'sensitivity.zip')}
    target = folder/'checks.json'
    if target.exists() and read(target)['sha256'] != hashes:
        raise ValueError('Archived records changed after verification')
    rows = defaultdict(list)
    with ZipFile(folder/'solutions.zip') as main, ZipFile(folder/'sensitivity.zip') as extra:
        for archive, cases in [(main, sources), (extra, paths(50))]:
            expected = sorted(f'{p.stem}_{s}.json' for p in cases for s in SEEDS)
            if sorted(archive.namelist()) != expected:
                raise ValueError(f'Incomplete or duplicated trials in {archive.filename}')
        for path in sources:
            for split, group in case_rows(main, path, extra):
                rows[split].extend(group)
    for split, trials in rows.items():
        tables(folder, trials, '' if split == 'main' else 'sensitivity_')
    base = rows['main']
    elapsed = {k: [r[k+'_wall'] for r in base] for k in POLICIES}
    elapsed['sequential_75'] = [r['sequential_wall'] for r in rows['sensitivity']]
    extra = rows['sensitivity']
    report = dict(sha256=hashes, tolerance=EPS, blocks=len(base), attempts=len(base)*len(POLICIES),
                  statuses=Counter(r[k+'_status'] for r in base for k in POLICIES),
                  transport_only=len(sources)*len(SEEDS), additional_transport_only=len(paths(50))*len(SEEDS),
                  sensitivity=Counter(r['sequential_status'] for r in extra),
                  max_first_wall=max(r['first_seconds'] for r in base),
                  max_sensitivity_first_wall=max(r['first_seconds'] for r in extra),
                  mean_wall={k: mean(v) for k, v in elapsed.items()}, max_wall={k:max(v) for k,v in elapsed.items()},
                  mean_cpu={k:mean(r[k+'_cpu'] for r in base) for k in POLICIES},
                  full_budget_overruns_100ms={k:sum(t > SECONDS+.1 for t in v) for k,v in elapsed.items()},
                  seven_closed=sum(r['size']==7 and r['joint'] is not None and abs(r['joint']-r['lower']) <= EPS
                                   for r in base),
                  seven_first_closed=sum(r['size']==7 and r['cap_pct']==100 and
                                         abs(r['transport_first']-r['transport_floor']) <= EPS for r in base))
    write(target, report)
    print(report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    verify(parser.parse_args().folder)
