"""Matched analysis for the strict panel. Old results are read only as exposure controls."""
import argparse
from collections import Counter
from pathlib import Path
from statistics import fmean

from tools.data.build_jakarta_v2 import rows, json_bytes
from .common import EPS
from .phase8_cap_analysis import (aggregate, compared, groups, operations,
                                  partitions, policies, summary)
from .phase8_sensitivity import ANCHORS, BASE, ROOT
from .phase8_sensitivity_analysis import estimate, matched, paired
from .strict_experiment import DATA, SEED, caps_for, read, require, sha
from .verify_strict import BLOCKS, csv, output_files

OLD_RUNS = '320f71879b56aa1b02716ae006cd0f3a35da678a789f95df17d0059c2e43f9e3'
OLD_RELOCATION = 'a3f316680eca64e62e544cb45dea1543ea40c5a6753ea9108b1583843774ba6f'
OLD_PRICES = '4ee891753935b17ce50eb9862bf7c36399f706b09bb3a195d87b775d9163ba8e'


def read_blocks(folder, path, filename, blocks):
    return [r for b in blocks for r in rows(folder/path/b/filename)]


def checked_runs(folder, blocks):
    data = read_blocks(folder, 'audit', 'runs.csv', blocks)
    limits = read_blocks(folder, 'bounds', 'limits.csv', blocks)
    bounds = {r['key']: r for r in limits}
    require(len(data) == len(limits) == len(bounds) and
            {r['key'] for r in data} == set(bounds), 'Missing costs')
    sources = {(r['case'], r['scenario']): r['sha256'] for r in
               read_blocks(folder, 'audit', 'transport.csv', blocks)}
    moved = {k: v['site'] for k, v in read(DATA/'design.json')['locations'].items()}
    for r in data:
        b = bounds[r['key']]
        require(int(r['seed']) == SEED and r['status'] != 'ERROR' and
                b['first_sha256'] == sources[r['case'], r['scenario']], r['key'])
        r.update(pool_lb=b['pool_lb'], cost_lb=b['cost_lb'], bound_status=b['bound_status'],
                 gap_pct=None, moved_site_orders=None)
        if r['status'] == 'FEASIBLE':
            obj = float(r['objective'])
            require(int(r['colocated_trips']) == 0 and float(b['cost_lb']) <= obj+EPS and
                    int(b['pool_lb']) <= int(r['pool']) and int(r['final_replay']) == 1, r['key'])
            r['gap_pct'] = max(0., 100*(obj-float(b['cost_lb']))/obj)
            r['moved_site_orders'] = r['assignment'].split('|').count(moved[r['hub']])
    return data


def adjacent(data):
    for keys, block in partitions(data, ('scenario','case','hub','orders','boxes','policy')):
        ordered = sorted(block, key=lambda r: -int(r['cap']))
        require([int(r['pct']) for r in ordered] == list(caps_for(keys['scenario'])), keys)
        for a, b in zip(ordered, ordered[1:]):
            yield dict(**keys, loose=a['pct'], tight=b['pct'], loose_cap=a['cap'],
                       tight_cap=b['cap'], **compared(a, b))


def old_panel(data):
    for name, code in {**ANCHORS, 'results/runs.csv': OLD_RUNS, 'prices/pairs.csv': OLD_PRICES}.items():
        require(sha(BASE/name) == code, name)
    sensitivity = ROOT/'sensitivity/audit/runs.csv'
    require(sha(sensitivity) == OLD_RELOCATION, sensitivity)
    sources = read(BASE/'audit/sources.json')
    locations = read(DATA/'design.json')['locations']
    plan = read(BASE/'plan.json')
    ref = {r['key']:r for r in plan['tasks'] if r['scenario']=='base'}
    current = {(r['case'], r['pct'], r['policy']): r for r in data if r['scenario']=='strict'}
    original, prior, exposure = [], [], []
    for r in rows(BASE/'results/runs.csv') + rows(sensitivity):
        old = r['scenario'] == 'base' and r['key'] in ref and 'archived' not in r
        repeat = r['scenario'] == 'relocate'
        k = (r['case'], r['pct'], r['policy'])
        if not (old or repeat) or k not in current:
            continue
        new = current[k]
        require(all(r[x] == new[x] for x in ('seed','boxes','cap','orders','hub')), k)
        (original if old else prior).append(r)
        count = None
        if old and r['status'] == 'FEASIBLE':
            name = 'routes/'+r['key']+'.json'
            path = BASE/name
            require(sha(path) == sources[name], r['key'])
            route = read(path)
            require(route['job'] == ref[r['key']] and
                    abs(route['result']['info']['objective']-float(r['objective'])) <= EPS, k)
            assignment = route['result']['assignment']
            require(len(assignment) == int(r['orders']), k)
            site = locations[r['hub']]['site']
            count = list(assignment.values()).count(site)
        exposure.append(dict(case=r['case'], orders=r['orders'], hub=r['hub'], pct=r['pct'],
                             policy=r['policy'], origin='colocated' if old else 'repeat_relocation',
                             previous_colocated_orders=count, previous_trips=r['colocated_trips'],
                             new_moved_orders=new['moved_site_orders'], **compared(r, new)))
    require(len(original)==len(current) and len(prior)==sum(k[0].endswith('R01') for k in current),
            'Incomplete historical comparison')
    return original, prior, exposure


def exposure_report(data):
    for tags, block in partitions(data, ('origin','pct','policy')):
        for field, value, subset in groups(block):
            both = [r for r in subset if r['gain'] is not None]
            volume = sum(int(r['orders']) for r in both)
            old = sum(int(r['previous_colocated_orders'] or 0) for r in both)
            moved = sum(int(r['new_moved_orders']) for r in both)
            avg_abs = fmean(abs(r['gain']) for r in both) if both else None
            yield dict(**tags, group=field, value=value, **summary(subset), mean_absolute_change=avg_abs,
                       common_orders=volume, previous_colocated_orders=old, new_moved_orders=moved,
                       old_pct=100*old/volume if volume and tags['origin']=='colocated' else None,
                       moved_pct=100*moved/volume if volume else None)


def network_effect(current, historical, origin):
    """Compare gains only on complete four-way matches, including negative gains."""
    look = {(r['case'],r['pct'],r['reference']):r for r in historical}
    for tags, block in partitions(current, ('pct','reference')):
        targets = [r for r in block if (r['case'], r['pct'], r['reference']) in look]
        for field, value, subset in groups(targets):
            aligned = [(look[r['case'],r['pct'],r['reference']], r) for r in subset]
            paired = [(a,b) for a,b in aligned if a['gain'] is not None and b['gain'] is not None]
            left, right = [summary([x[i] for x in paired]) for i in range(2)]
            def change(k):
                return right[k]-left[k] if paired else None
            yield dict(origin=origin, **tags, group=field, value=value, n=len(aligned), common=len(paired),
                       old_mean=left['mean_gain'], strict_mean=right['mean_gain'], delta=change('mean_gain'),
                       old_pct=left['pooled_gain_pct'], strict_pct=right['pooled_gain_pct'],
                       delta_pp=change('pooled_gain_pct'),
                       smaller=sum(b['gain']+EPS < a['gain'] for a,b in paired),
                       larger=sum(a['gain']+EPS < b['gain'] for a,b in paired),
                       old_wins=left['wins'], new_wins=right['wins'],
                       old_losses=left['losses'], new_losses=right['losses'],
                       **estimate([(b['hub'],b['gain']-a['gain']) for a,b in paired]))


def decision_detail(data):
    for keys, block in partitions(data, ('scenario','case','hub','orders','pct')):
        by = {r['policy']:r for r in block}
        a,b = by['sequential'], by['joint']
        common = a['status'] == b['status'] == 'FEASIBLE'
        def delta(k):
            return float(a[k])-float(b[k]) if common else None
        diff = None
        if common:
            aa,bb = [r['assignment'].split('|') for r in (a,b)]
            require(len(aa) == len(bb) == int(a['orders']), keys)
            diff = sum(x!=y for x,y in zip(aa,bb))
            require(abs(delta('transport')+delta('packaging')-delta('objective')) < EPS, keys)
        yield dict(**keys, changed=diff, **compared(a,b), transport_gain=delta('transport'),
                   packaging_gain=delta('packaging'), pool_reduction=delta('pool'),
                   e1_km_reduction=delta('e1_km'), e2_km_reduction=delta('e2_km'))


def decision_summary(detail):
    for tags, block in partitions(detail, ('scenario','pct')):
        for field, value, subset in groups(block):
            valid = [r for r in subset if r['changed'] is not None]
            total = sum(int(r['orders']) for r in valid)
            changes = sum(r['changed'] for r in valid)
            means = {k:fmean(r[k] for r in valid) if valid else None for k in
                     ['transport_gain','packaging_gain','pool_reduction','e1_km_reduction','e2_km_reduction']}
            yield dict(**tags, group=field, value=value, **summary(subset), **means,
                       changed_orders=changes, orders=total, changed_pct=100*changes/total if total else None,
                       unchanged_cases=sum(r['changed']==0 for r in valid))


def model_summary(controls, data):
    panel = [r for r in controls+data if r['scenario']=='strict' and r.get('pct','100')=='100']
    for tags, block in partitions(panel, ('policy',)):
        for field, value, subset in groups(block):
            valid = [r for r in subset if r['status']=='FEASIBLE']
            means = {k:fmean(float(r[k]) for r in valid) if valid else None for k in
                     ('objective','packaging','transport','pool','e1_km','e2_km','wall')}
            yield dict(**tags, group=field, value=value, n=len(subset), feasible=len(valid), **means)


def tables(folder, blocks=BLOCKS):
    runs = checked_runs(folder, blocks)
    controls = read_blocks(folder,'audit','controls.csv',blocks)
    relative = [dict(r,scenario='base') if r['scenario']=='strict' else r for r in runs]
    pairs = [dict(r,scenario='strict') if r['scenario']=='base' else r for r in paired(relative)]
    current = [r for r in pairs if r['scenario']=='strict']
    old, prior, exposure = old_panel(runs)
    effect = list(network_effect(current, list(policies(old)), 'colocated'))
    effect.extend(network_effect(current, list(policies(prior)), 'repeat_relocation'))
    details = list(decision_detail(runs))
    changes = list(adjacent(runs))
    effects = list(matched([r for r in pairs if r['scenario']!='strict']))
    info = [read(folder/'audit'/b/'checks.json') for b in blocks]
    count = lambda k: sum(x[k] for x in info)
    totals = dict(tasks=count('tasks'), m6=Counter(r['status'] for r in runs),
                  controls=Counter(r['status'] for r in controls), final_replays=count('final_replays'),
                  order_routes=count('order_routes'), complete_reverse=count('complete_reverse'),
                  forward_units=count('forward_units'), reverse_units=count('reverse_units'),
                  transport=dict(sum((Counter(r['first']) for r in info),Counter())),
                  unresolved=Counter(r['reason'] for r in runs+controls if r['reason']),
                  adjacent=Counter(r['result'] for r in changes))
    if blocks == BLOCKS:
        hashes = read(folder/'audit/index/hashes.json')
        require(sha(folder/'plan.json')==hashes['plan_sha256'] and
                all(sha(folder/'audit'/b/k)==v for b,m in hashes['blocks'].items() for k,v in m.items()),
                'Audit has changed')
        require(len(runs)==2880 and len(controls)==645 and len(pairs)==1920 and
                count('tasks')==3525 and count('final_replays')==sum(r['status']=='FEASIBLE'
                for r in runs+controls), totals)
    files = dict(runs=runs, controls=controls, pairs=pairs,
                 summary=list(aggregate(pairs, ('scenario','pct','reference'))),
                 models=list(model_summary(controls,runs)), operations=list(operations(runs)),
                 adjacent=changes, tightening=list(aggregate(changes, ('scenario','policy','loose','tight'))),
                 decisions=details, decomposition=list(decision_summary(details)),
                 network=effect, costs=exposure, exposure=list(exposure_report(exposure)))
    if effects:
        files['matched'] = effects
    return files, totals


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--preview', action='store_true', help='Print completed base blocks without writing')
    args = parser.parse_args()
    selected = tuple(b for b in BLOCKS if b.startswith('base') and
                     (args.folder/'audit'/b/'checks.json').exists()) if args.preview else BLOCKS
    tables_out, checks = tables(args.folder, selected)
    if args.preview:
        for r in tables_out['network']:
            if r['reference']=='sequential' and r['group']=='all' and r['origin']=='colocated':
                print(r['pct'], r['common'], r['old_pct'], r['strict_pct'], r['new_wins'], r['new_losses'])
    else:
        output_files(args.folder/'results', {k+'.csv':csv(v) for k,v in tables_out.items()} |
                     {'checks.json':json_bytes(checks)}, args.check)
    print(checks)
