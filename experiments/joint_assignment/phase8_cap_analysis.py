"""Paired comparisons on audited cap runs, with explicit one-sided and missing cases."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean, median, pstdev

from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import rows, json_bytes
from .common import EPS
from .phase8_caps import SEED, RATIOS, require, sha
from .verify_phase8_caps import output_files


def groups(block):
    yield 'all', 'all', block
    for field in ('orders', 'hub'):
        for key in sorted({r[field] for r in block}, key=int if field == 'orders' else str):
            yield field, key, [r for r in block if r[field] == key]


def partitions(records, fields):
    collected = defaultdict(list)
    for r in records:
        collected[tuple(r[k] for k in fields)].append(r)
    for key, block in collected.items():
        yield dict(zip(fields, key)), block


def compared(a, b):
    """Positive gain means the right-hand solution costs less."""
    left = float(a['objective']) if a.get('objective') else None
    right = float(b['objective']) if b.get('objective') else None
    both = left is not None and right is not None
    value = left-right if both else None
    if both:
        label = 'tie' if abs(value) <= EPS else 'win' if value > 0 else 'loss'
    else:
        label = 'left_only' if left is not None else 'right_only' if right is not None else 'neither'
    return dict(result=label, left_cost=left, right_cost=right, gain=value,
                gain_pct=100*value/left if both and left else None)


def summary(block):
    labels = Counter(r['result'] for r in block)
    common = [r for r in block if r['gain'] is not None]
    gains = [r['gain'] for r in common]
    total = sum(r['left_cost'] for r in common)
    return dict(n=len(block), common=len(common), left_only=labels['left_only'],
                right_only=labels['right_only'], neither=labels['neither'], wins=labels['win'],
                ties=labels['tie'], losses=labels['loss'], mean_gain=fmean(gains) if gains else None,
                median_gain=median(gains) if gains else None, sd_gain=pstdev(gains) if gains else None,
                pooled_gain_pct=100*sum(gains)/total if total else None)


def aggregate(records, fields):
    for tags, block in partitions(records, fields):
        for group, value, subset in groups(block):
            yield dict(**tags, group=group, value=value, **summary(subset))


def pilot_comparison(folder, archive, prototype):
    runfile = archive / 'results/runs.csv'
    require(sha(runfile) == '4fe9d5eaf39489bfa2d89eb05983e3ec238e90b5fe7e31c97d40f8ad3c6c4e3a',
            'Unexpected original pilot results')
    final = rows(folder / 'pilot_audit/runs.csv')
    prior = rows(prototype / 'pilot_audit/runs.csv')
    original = rows(runfile)
    require(len(prior) == len(final) == 360 and len(original) == 585, 'Incomplete pilots')
    comparisons = []
    for label, left in [('original', original), ('prototype', prior)]:
        index = {(r['case'], r['scenario'], r['policy']): r for r in left}
        for r in final:
            a = index[r['case'], r['scenario'], r['policy']]
            require(int(a['seed']) == int(r['seed']) == SEED and a['boxes'] == r['cap'] == r['boxes'], r['key'])
            comparisons.append(dict(reference=label, case=r['case'], scenario=r['scenario'], policy=r['policy'],
                                    orders=r['orders'], hub=r['hub'], boxes=r['boxes'],
                                    old_trips=a['e1_trips'], new_trips=r['e1_trips'], **compared(a, r)))
    return {'comparisons.csv': csv_bytes(comparisons),
            'summary.csv': csv_bytes(list(aggregate(comparisons, ('reference', 'scenario', 'policy'))))}


def policies(runs):
    for keys, block in partitions(runs, ('scenario','case','hub','orders','boxes','pct','cap')):
        index = {r['policy']: r for r in block}
        require(len(index)==len(block)==3, keys)
        for policy in ('sequential', 'fixed'):
            a, b = index[policy], index['joint']
            pair = compared(a, b)
            # Cost intervals for the actual locked decision vs the full free problem.
            known = pair['gain'] is not None and a['cost_lb'] and b['cost_lb']
            yield dict(**keys, reference=policy, **pair,
                       saving_lb=max(0., float(a['cost_lb'])-float(b['objective'])) if known else None,
                       saving_ub=max(0., float(a['objective'])-float(b['cost_lb'])) if known else None)


def matched_effects(pairs):
    initial = {(r['case'],r['pct']):r for r in pairs if r['scenario']=='base' and r['reference']=='sequential'}
    for keys, block in partitions([r for r in pairs if r['reference']=='sequential' and r['scenario']!='base'],
                                  ('scenario','pct')):
        for field, value, subset in groups(block):
            paired = [(initial[r['case'],r['pct']]['gain'], r['gain']) for r in subset]
            gains = [(x,y) for x,y in paired if x is not None and y is not None]
            change = [y-x for x,y in gains]
            yield dict(**keys, group=field, value=value, n=len(subset), common=len(gains),
                       base_gain=fmean(x for x,_ in gains) if gains else None,
                       scenario_gain=fmean(y for _,y in gains) if gains else None,
                       mean_delta=fmean(change) if gains else None, median_delta=median(change) if gains else None,
                       sd_delta=pstdev(change) if gains else None)


def operations(runs):
    fields = ('pool','reused','objective','wall','transport','packaging','e1_km','e2_km','e1_trips','e2_trips',
              'out_trips','back_trips','delivery_lb','pickup_lb','max_full_kg','max_full_vol',
              'max_empty_kg','max_empty_vol','candidates','active_sites','cost_lb','gap_pct','pool_lb')
    for keys, block in partitions(runs, ('scenario','pct','policy')):
        for field, value, subset in groups(block):
            ok = [r for r in subset if r['status']=='FEASIBLE']
            orders = sum(int(r['orders']) for r in ok)
            changed = sum(int(r['changed_nearest']) for r in ok)
            yield dict(**keys, group=field, value=value, n=len(subset), feasible=len(ok),
                       pct_feasible=100*len(ok)/len(subset), changed_pct=100*changed/orders if orders else None,
                       active_cap=sum(r['pool']==r['cap'] for r in ok),
                       **{'mean_'+k: fmean(float(r[k]) for r in ok) if ok else None for k in fields})


def tightening(runs):
    for keys, block in partitions(runs, ('scenario','case','hub','orders','boxes','policy')):
        ordered = sorted(block, key=lambda r: -int(r['cap']))
        require([int(r['pct']) for r in ordered]==list(RATIOS), keys)
        for a,b in zip(ordered, ordered[1:]):
            pair = compared(a,b)
            yield dict(**keys, loose=a['pct'], tight=b['pct'], loose_cap=a['cap'], tight_cap=b['cap'],
                       **pair, reverse=pair['result']=='win', tight_only=pair['result']=='right_only')


def tables(folder):
    data = rows(folder/'audit/runs.csv')
    bounds = {r['key']:r for r in rows(folder/'bounds/limits.csv')}
    require(len(data)==len(bounds)==2520 and {r['key'] for r in data}==set(bounds), 'Incomplete cap run')
    for r in data:
        b = bounds[r['key']]
        require(int(r['seed']) == SEED and r['status'] != 'ERROR', r['key'])
        r.update(pool_lb=b['pool_lb'], cost_lb=b['cost_lb'], gap_pct=None)
        if r['status']=='FEASIBLE':
            obj = float(r['objective'])
            require(float(b['cost_lb']) <= obj+EPS and int(b['pool_lb']) <= int(r['pool']), r['key'])
            r['gap_pct'] = max(0., 100*(obj-float(b['cost_lb']))/obj)
    pairs = list(policies(data))
    changes = list(tightening(data))
    report = dict(tasks=len(data), status=Counter(r['status'] for r in data),
                  paired=Counter(r['result'] for r in pairs if r['reference']=='sequential'),
                  adjacent=len(changes), tightening=Counter(r['result'] for r in changes),
                  reasons=Counter(r['reason'] for r in data if r['reason']))
    return {'checks.json': json_bytes(report), 'runs.csv': csv_bytes(data), 'pairs.csv': csv_bytes(pairs),
            'summary.csv': csv_bytes(list(aggregate(pairs, ('scenario','pct','reference')))),
            'operations.csv': csv_bytes(list(operations(data))),
            'matched.csv': csv_bytes(list(matched_effects(pairs))),
            'adjacent.csv': csv_bytes(changes),
            'tightening.csv': csv_bytes(list(aggregate(changes, ('scenario','policy','loose','tight'))))}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--pilot', nargs=2, type=Path, metavar=('ARCHIVE','PROTOTYPE'))
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if args.pilot:
        output_files(args.folder/'improvement', pilot_comparison(args.folder, *args.pilot), args.check)
        print('360 matched pilot tasks per version')
    else:
        files = tables(args.folder)
        output_files(args.folder/'results', files, args.check)
        print(files['checks.json'].decode())
