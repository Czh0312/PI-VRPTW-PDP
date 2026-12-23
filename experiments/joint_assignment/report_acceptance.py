"""Evaluate predeclared V5 gates. Retain missing rows and report the two runs separately."""
from math import ceil
from statistics import fmean

from tools.data.build_jakarta_v2 import json_bytes, rows
from .audit_reuse import csv
from .common import EPS
from .compare_dispatch import BASE, reference, require, sha
from .phase8_cap_analysis import compared, partitions, summary, tightening
from .report_dispatch import deltas
from .report_search import historical
from .report_stability import repeat_pairs
from .run_acceptance import GATES, read

LEVEL = ('scenario','orders')
CELL = (*LEVEL,'pct')
POLICIES = ('fixed','sequential','joint')


def pairs(runs, cohort):
    for tags,block in partitions(runs,('repeat','scenario','case','hub','orders','boxes','cap','pct')):
        by = {r['policy']:r for r in block}
        require(len(block)==3 and set(by)==set(POLICIES),tags)
        b = by['joint']
        for control in POLICIES[:2]:
            a = by[control]
            values = deltas(a,b)
            extras = {}
            if values['gain'] is not None:
                for layer in ('e1','e2'):
                    extras[layer+'_extra'] = -float(a[layer+'_rate'])*values[layer+'_km_gain']
                extras['pack_extra'] = -values['packaging_gain']
                require(abs(values['gain']+sum(extras.values()))<EPS,tags)
                for field in ('initial_cost','after_assignment','before','pre_truck'):
                    extras[field+'_gap'] = float(b[field])-float(a[field]) if a[field] and b[field] else None
            yield dict(tags,control=control,joint_key=b['key'],control_key=a['key'],
                       historical_23=int(b['key'] in cohort),**values,**extras)


def persistent(paired):
    for tags,block in partitions(paired,('control','scenario','orders','case','cap','pct','joint_key','historical_23')):
        by = {int(r['repeat']): r for r in block}
        require(len(block)==2 and set(by)=={1,2},tags)
        a,b = by[1],by[2]
        both = a['result']==b['result']=='loss'
        result = dict(tags,result1=a['result'],result2=b['result'],gain1=a['gain'],gain2=b['gain'],
                      persistent_loss=int(both),persistent_win=int(a['result']==b['result']=='win'),
                      persistent_tie=int(a['result']==b['result']=='tie'))
        if both:
            for k in ('initial_cost_gap','after_assignment_gap','before_gap','pre_truck_gap',
                      'e1_extra','e2_extra','pack_extra',
                      'changed_orders','e1_trips_gain','pool_gain'):
                if all(r[k] is not None for r in block):
                    result[k] = fmean(r[k] for r in block)
            result['extra'] = -fmean(r['gain'] for r in block)
        yield result


def aggregates(paired):
    for fields in [(),('scenario',),('orders',),('pct',),LEVEL,('scenario','pct'),CELL]:
        for tags,block in partitions(paired,('repeat','control',*fields)):
            valid = [r for r in block if r['gain'] is not None]
            yield dict.fromkeys(CELL,'all') | tags | summary(block) | dict(
                total_gain=sum(r['gain'] for r in valid) if valid else None,
                worst_gain=min((r['gain'] for r in valid),default=None))


def stability(repeated):
    for fields in [(),('scenario',),('policy',),LEVEL,(*LEVEL,'policy')]:
        for tags,block in partitions(repeated,fields):
            valid = [r for r in block if r['both_feasible']]
            changes = sorted(r['abs_delta'] for r in valid)
            yield dict.fromkeys((*LEVEL,'policy'),'all') | tags | dict(
                tasks=len(block),both_feasible=len(valid),same_initial=sum(r['same_start'] for r in block),
                both_no_start=sum(r['both_empty'] for r in block),one_no_start=sum(r['one_empty'] for r in block),
                same_cost=sum(r['same_cost'] for r in valid),same_map=sum(r['same_map'] for r in valid),
                same_after_sorting_stop_ids=sum(r['same_after_sorting_stop_ids'] for r in valid),
                same_final=sum(r['same_final'] for r in valid),mae=fmean(changes) if valid else None,
                p95=changes[ceil(.95*len(valid))-1] if valid else None,maximum=changes[-1] if valid else None)


def resources(runs):
    for tags,b in partitions(runs,('repeat',*LEVEL,'policy')):
        times = sorted(float(r['wall']) for r in b)
        yield dict(tags,n=len(b),starts=sum(int(r['initial_feasible']) for r in b),
                   final=sum(int(r['final_replay']) for r in b),over=sum(t>6 for t in times),
                   mean=fmean(times),p95=times[ceil(.95*len(b))-1],maximum=times[-1],
                   max_iterations=max(int(r['first_iterations'])+int(r['iterations']) for r in b))


def repeat_detail(runs):
    by = {(r['key'],int(r['repeat'])):r for r in runs}
    for entry in repeat_pairs(runs):
        a,b = (by[entry['key'],i] for i in (1,2))
        entry.update({k:a[k] for k in ('scenario','orders','boxes','cap')})
        entry['same_after_sorting_stop_ids'] = int(bool(a['ordered_stop_id']) and
                                                   a['ordered_stop_id']==b['ordered_stop_id'])
        for i,r in enumerate((a,b),1):
            for k in ('seed_source','pre_seed_seconds','construction_evaluations','seed_timeout','cutoffs'):
                entry[f'{k}_{i}'] = r[k]
        yield entry


def breakdown(paired):
    """Signed component costs on common pairs. Positive values mean extra joint spend."""
    for fields in [LEVEL,CELL]:
        for tags,block in partitions(paired,('repeat','control',*fields)):
            ok = [r for r in block if r['gain'] is not None]
            cost = {k:sum(r[k] for r in ok) for k in ('e1_extra','e2_extra','pack_extra')}
            yield dict(pct='all') | tags | dict(common=len(ok),**cost,total_extra=-sum(r['gain'] for r in ok),
                same_map=sum(not r['changed_orders'] for r in ok),
                more_truck_trips=sum(r['e1_trips_gain']<0 for r in ok),
                fewer_boxes=sum(r['pool_gain']>0 for r in ok),
                losses_after_assignment=sum(r['after_assignment_gap']>EPS for r in ok),
                final_losses=sum(r['result']=='loss' for r in ok))


def compare_v1(runs):
    """Matched historical reference. No timing comparison across machines or versions."""
    name = 'results/runs.csv'
    require(sha(BASE/name)==reference()[name],name)
    old = {r['key']:r for r in rows(BASE/name)}
    matches = []
    for r in runs:
        if r['key'] not in old:
            continue
        v1 = old[r['key']]
        fields = ('scenario','orders','policy','pct','case','cap','boxes','seed','e1_rate','e2_rate')
        require(all(r[k]==v1[k] for k in fields),r['key'])
        matches.append(dict(repeat=r['repeat'],scenario=r['scenario'],policy=r['policy'],
                            orders=r['orders'],pct=r['pct'],**compared(v1,r)))
    require(len(matches)==2*1620,'Historical overlap')
    for fields in [(),('orders',),('pct',)]:
        for tags,b in partitions(matches,('repeat','scenario','policy',*fields)):
            yield dict(orders='all',pct='all') | tags | summary(b)


def control_replay(runs):
    """Independent regression comparison to the earlier three-worker V5 run."""
    root = BASE.parent/'m6_strict_v5_control_20261217'
    manifest = root/'evidence/files.json'
    require(sha(manifest)=='9fcf7f88fcd105ef6f9ffa3f7c6b345acb3c4973965a04455797c00ac41533d9',root)
    name = 'audit/runs.csv'
    require(sha(root/name)==read(manifest)[name],name)
    prior = {(r['key'],r['repeat']):r for r in rows(root/name)}
    for r in runs:
        if r['scenario']!='tight' or r['orders']!='50' or r['policy']=='fixed':
            continue
        a = prior[r['key'],r['repeat']]
        require(all(r[k]==a[k] for k in ('seed','charge','first_iterations','cap','policy')),r['key'])
        yield dict(key=r['key'],repeat=r['repeat'],same_initial=int(a['initial_id']==r['initial_id']),
                   same_final=int(a['final_id']==r['final_id']),**compared(a,r))


def decision(checks, same, cells, outcomes):
    """Counts must cover the whole planned panel, including any failed or one-sided runs."""
    tight = [r for r in outcomes if r['scenario']=='tight' and r['orders']=='50'
             and r['control']=='sequential']
    require(len(cells)==144 and len(tight)==140 and sum(r['historical_23'] for r in tight)==23
            and same['tasks']==3780 and checks['tasks']==7560,'Acceptance denominators')
    failures = [r for r in cells if r['total_gain'] is None or r['total_gain'] < -EPS]
    losses = sum(r['persistent_loss'] for r in tight)
    gates = dict(zip(GATES,(
        checks['initial']==checks['final']==checks['tasks'],
        checks['over_6']==0 and checks['max_iterations']<=100000,
        all(same[k]==same['tasks'] for k in ('same_initial','same_cost','same_map','same_final')),
        not failures,
        not losses,
    ),strict=True))
    return dict(freeze=all(gates.values()),gates=gates,stability=same,
                failed_cells=len(failures),tested_cells=len(cells),tight50_persistent=losses,
                persistent={c:sum(r['persistent_loss'] for r in outcomes if r['control']==c)
                            for c in POLICIES[:2]})


def report(root):
    runs = rows(root/'audit/runs.csv')
    cohort = historical()
    paired = list(pairs(runs,cohort))
    outcomes = list(persistent(paired))
    focus = [r for r in outcomes if r['control']=='sequential' and r['historical_23']]
    totals = list(aggregates(paired))
    cells = [r for r in totals if all(r[k]!='all' for k in CELL)]
    repeats = list(repeat_detail(runs))
    stats = list(stability(repeats))
    control = list(control_replay(runs))
    adjacent = [dict(tags,**r) for tags,block in partitions(runs,('repeat',)) for r in tightening(block)]
    require(len(paired)==5040 and len(outcomes)==2520 and len(focus)==23 and
            len(control)==560 and len(adjacent)==5670 and all(r['n']==35 for r in cells),'Missing pair')
    report = decision(read(root/'audit/checks.json'),stats[0],cells,outcomes)
    data = dict(pairs=paired,outcomes=outcomes,focus=focus,summary=totals,cells=cells,
                repeats=repeats,stability=stats,timing=list(resources(runs)),v1=list(compare_v1(runs)),
                control=control,adjacent=adjacent,breakdown=list(breakdown(paired)))
    return {k+'.csv':csv(v) for k,v in data.items()} | {'decision.json':json_bytes(report)}
