"""Measure actual repeat dispersion with matched, unselected walls and plans."""
import argparse
from math import ceil
from pathlib import Path
from statistics import fmean, median

from tools.data.build_jakarta_v2 import json_bytes, rows
from .audit_reuse import csv, output_files
from .compare_stability import ARMS, read, require, sha, source, spec
from .common import EPS
from .report_reuse import compare, deltas, grouped, partitions, timing, totals


def repeat_pairs(records):
    for tags,b in partitions(records,('method','key','case','hub','pct','policy')):
        by = {int(x['repeat']):x for x in b}
        require(len(b)==2 and set(by)=={1,2},tags)
        a,z = by[1],by[2]
        ia,iz = a['initial_id'],z['initial_id']
        paired = all(r['status']=='FEASIBLE' for r in (a,z))
        if paired and tags['policy']=='sequential':
            require(a['assignment']==z['assignment'],tags)
        row = dict(**tags,first_status=a['status'],second_status=z['status'],
                   both_started=int(bool(ia and iz)),both_empty=int(not ia and not iz),
                   same_start=int(bool(ia and ia==iz)),same_final=int(paired and a['final_id']==z['final_id']),
                   one_empty=int(bool(ia)!=bool(iz)),both_feasible=int(paired),
                   same_layout=int(bool(a['layout_id'] and a['layout_id']==z['layout_id'])),
                   equal_trials=int((a['wave_plans'] or '0')==(z['wave_plans'] or '0')),
                   attempts_1=a['wave_plans'],attempts_2=z['wave_plans'],
                   seed_cost_1=a['initial_cost'],seed_cost_2=z['initial_cost'])
        if paired:
            x,y = float(a['objective']),float(z['objective'])
            row.update(cost1=x,cost2=y,abs_delta=abs(y-x),relative_pct=200*abs(y-x)/(x+y),
                       same_cost=int(abs(y-x)<=EPS),same_map=int(a['assignment']==z['assignment']),
                       pool_abs=abs(int(a['pool'])-int(z['pool'])),
                       e1_abs=abs(float(a['e1_km'])-float(z['e1_km'])),
                       e2_abs=abs(float(a['e2_km'])-float(z['e2_km'])))
        yield row


def stability(records):
    for fields in [('method',),('method','policy'),('method','policy','pct'),('method','hub')]:
        for tags,block in partitions(records,fields):
            valid = [r for r in block if r['both_feasible']]
            values = sorted(r['abs_delta'] for r in valid)
            complete = [r for r in valid if r['same_start']]
            both = [r for r in block if r['both_started']]
            yield dict(policy='all',pct='all',hub='all') | tags | dict(
                n=len(block),common=len(valid),both_started=len(both),
                same_initial=sum(r['same_start'] for r in block),
                both_empty=sum(r['both_empty'] for r in block),one_empty=sum(r['one_empty'] for r in block),
                layout_matches=sum(r['same_layout'] for r in block) if tags['method']=='v4' else None,
                equal_trials=sum(r['equal_trials'] for r in block),
                same_objective=sum(r['same_cost'] for r in valid),same_assignment=sum(r['same_map'] for r in valid),
                same_timetable=sum(r['same_final'] for r in valid),
                varied_after_identical_start=sum(1-r['same_cost'] for r in complete),
                initial_mae=fmean(abs(float(r['seed_cost_1'])-float(r['seed_cost_2'])) for r in both) if both else None,
                mae=fmean(values) if values else None,median=median(values) if values else None,
                p95=values[ceil(.95*len(values))-1] if values else None,maximum=max(values) if values else None,
                pooled_pct=200*sum(values)/sum(r['cost1']+r['cost2'] for r in valid) if valid else None,
                pool_mae=fmean(r['pool_abs'] for r in valid) if valid else None,
                average_cost=fmean((r['cost1']+r['cost2'])/2 for r in valid) if valid else None)


def coverage(data):
    for tags,group in partitions(data,('arm','policy')):
        timed = [r for r in group if r['seed_timeout']]
        seeds = [r for r in group if r['initial_id']]
        yield dict(**tags,n=len(group),tried=sum(int(r['wave_plans'] or 0)>0 for r in group),
                   adopted=sum(int(r['seed_accepted'] or 0)>0 for r in group),starts=len(seeds),
                   trial_mean=fmean(int(r['wave_plans'] or 0) for r in group),
                   quota_met=sum(int(r['counts_met']) for r in group) if tags['arm'].startswith('v4') else None,
                   timed_out=len(timed) if tags['arm'].startswith('v4') else None,
                   seed_wall=fmean(float(r['seed_wall']) for r in group),
                   initial_mean=fmean(float(r['initial_cost']) for r in seeds) if seeds else None)


def upgrades(data):
    for tags,block in partitions(data,('repeat','key','case','hub','orders','policy','pct','cap')):
        versions = {v['method']:v for v in block}
        require(len(block)==len(versions)==2,tags)
        a,b = versions['v3b'],versions['v4']
        require(a['charge']==b['charge'] and a['first_iterations']==b['first_iterations'],tags)
        effect = deltas(a,b)
        if tags['policy']=='sequential' and effect['gain'] is not None:
            require(effect['changed_orders']==0,tags)
        yield dict(**tags,**effect)


def outcome_changes(pairs):
    for tags,b in partitions(pairs,('case','pct','hub')):
        by = {x['arm']:x for x in b}
        require(len(b)==len(by)==4,tags)
        for method in ('v3b','v4'):
            a,z = by[method+'_1'],by[method+'_2']
            yield dict(**tags,method=method,first=a['result'],second=z['result'],
                       same_outcome=int(a['result']==z['result']),
                       gain1=a['gain'],gain2=z['gain'],
                       delta=abs(a['gain']-z['gain']) if None not in (a['gain'],z['gain']) else None)


def revisit(folder,data,pairs):
    costs = {(r['arm'],r['key']):r for r in data}
    outcomes = {(r['arm'],r['joint_key']):r for r in pairs}
    for prior in rows(folder/'diagnosis/diagnosis.csv'):
        for arm in ARMS:
            key = prior['right']
            row = costs[arm,key]
            case = dict(group=prior['group'],arm=arm,key=key,case=prior['case'],pct=prior['pct'],
                        previous=prior['initial_gain'],attempts=row['wave_plans'],initial=row['initial_cost'],
                        objective=row['objective'],start_source=row['seed_source'])
            if prior['group']=='joint_loss':
                current = outcomes[arm,key]
                yield dict(**case,comparison='sequential minus joint',gain=current['gain'],result=current['result'])
            else:
                # The old V3 member is the same historical reference for each new timed run.
                gain = float(prior['left_original'])-float(row['objective']) if row['objective'] else None
                outcome = ('missing' if gain is None else 'tie' if abs(gain)<=EPS else 'win' if gain>0 else 'loss')
                yield dict(**case,comparison='archived V3 minus current sequential',gain=gain,result=outcome)


def compute(folder):
    src = folder/'audit'
    data = rows(src/'runs.csv')
    require(read(folder/'plan.json')==spec() and len(data)==1120 and
            all(sha(folder/k)==v for k,v in read(src/'sources.json').items()),'Audit input')
    for r in data:
        for key in ('seed_accepted','retime_accepted','shift_accepted','tail_accepted','merge_accepted'):
            r[key] = int(r[key] or 0)
        r['pre_truck'] = r['pre_truck'] or None
    pairs = list(compare(data))
    repeats = list(repeat_pairs(data))
    changes = list(upgrades(data))
    require(len(repeats)==len(pairs)==len(changes)==560,'Pairing')
    trials = list(outcome_changes(pairs))
    pooled = [dict(p,arm=p['arm'].split('_')[0]) for p in pairs]
    methods = changes+[dict(r,repeat='all') for r in changes]
    loop = list(revisit(folder,data,pairs))
    require(len(loop)==152,'Previous losses')
    tables = dict(pairs=pairs,summary=grouped(pairs+pooled,('arm','scenario')),
                  changes=changes,upgrades=grouped(methods,('repeat','policy')),
                  repeats=repeats,stability=list(stability(repeats)),
                  coverage=list(coverage(data)),outcomes=trials,
                  revisit=loop,totals=list(totals(data,rows(src/'trucks.csv'))),timing=list(timing(data)))
    return {n+'.csv':csv(t) for n,t in tables.items()}


def evidence(folder):
    data = {f.relative_to(folder).as_posix():sha(f) for f in sorted(folder.rglob('*'))
            if f.is_file() and f.suffix in ('.json','.csv','.png') and
            'evidence' not in f.relative_to(folder).parts}
    modules = {n:source(n) for n in ('stable_seed','compare_stability','audit_stability',
                                     'report_stability','plot_stability')}
    return {'files.json':json_bytes(data),'modules.json':json_bytes(modules)}


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--seal',action='store_true')
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    if args.seal:
        output_files(args.folder/'evidence',evidence(args.folder),args.check)
        print(len(read(args.folder/'evidence/files.json')),'evidence files')
    else:
        output_files(args.folder/'results',compute(args.folder),args.check)
        print(read(args.folder/'audit/checks.json'))
