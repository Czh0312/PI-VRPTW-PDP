"""Matched panels for stock, first-mile travel, total cost and the cost of assignment freedom."""
import argparse
from collections import Counter
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes, rows
from .audit_reuse import blocks, csv, output_files
from .compare_reuse import PREVIOUS, plan, read, require, sha, source
from .report_dispatch import compare, deltas, partitions, report, timing

STEPS = [('archive','v2'),('archive','v3'),('v2','v3'),('v2','clock'),('clock','wait'),
         ('wait','sweep'),('sweep','v3'),('v2','wait'),('v2','sweep')]
COUNTERS = ('wave_plans','seed_accepted','retime_accepted','shift_accepted','merge_accepted',
            'tail_accepted','projections','decodes','seed_wall','truck_wall','pre_truck')


def data(folder):
    spec = read(folder/'plan.json')
    require(spec==plan(),'Changed plan')
    index = read(folder/'acceptance/index.json')
    prior = read(PREVIOUS/'evidence/files.json')
    runs, trucks = [], []
    for arm,name,jobs in blocks(spec):
        root = folder/arm
        src = root/'audit'/name
        require(all(sha(src/path)==h for path,h in index[arm+'/'+name].items()),src)
        require(all(sha(root/path)==h for path,h in read(src/'sources.json').items()),root)
        trucks.extend(rows(src/'trucks.csv'))
        reference = 'v2/audit/'+name+'/runs.csv'
        require(sha(PREVIOUS/reference)==prior[reference],name)
        old = {r['key']:r for r in rows(PREVIOUS/reference)}
        group = rows(src/'runs.csv')
        require({j['key'] for j in jobs}==set(old)=={r['key'] for r in group},name)
        for row in group:
            key = row['key']
            earlier = old[key]
            require(all(row[k]==earlier[k] for k in ('seed','orders','pct','case','cap','policy','charge',
                    'first_iterations','e1_rate','e2_rate','scenario')),key)
            if arm=='v2':
                runs.append(dict(earlier,arm='archive'))
            d = read(root/'routes'/(key+'.json'))['result']['info']['dispatch']
            row.update({k:d.get(k) for k in COUNTERS})
            runs.append(row)
    require(Counter(r['arm'] for r in runs)==dict(archive=120,v2=120,v3=120,clock=40,wait=40,sweep=40),
            'Incomplete arms')
    return runs,trucks


def improvements(runs):
    keys = ('key','scenario','case','orders','hub','policy','pct','cap')
    for tags,group in partitions(runs,keys):
        by = {r['arm']:r for r in group}
        require(len(by)==len(group),tags)
        for a,b in STEPS:
            if a not in by or b not in by:
                continue
            diff = deltas(by[a],by[b])
            if tags['policy']=='sequential' and diff['gain'] is not None:
                require(diff['changed_orders']==0,tags)
            yield dict(**tags,previous=a,candidate=b,**diff)


def grouped(records,cols):
    return list(report(records,(*cols,'pct')))+list(report([dict(r,pct='all') for r in records],(*cols,'pct')))


def omit(pairs):
    for arm in ('archive','v2','clock','wait','sweep','v3'):
        for cap in ('100','80','60','50','all'):
            panel = [r for r in pairs if r['arm']==arm and int(r['orders'])==50
                     and (r['pct']==cap or cap=='all') and r['gain'] is not None]
            for hub in sorted({r['hub'] for r in panel}):
                left = [r for r in panel if r['hub']!=hub]
                if left:
                    yield dict(arm=arm,pct=cap,omitted=hub,n=len(left),
                               gain_pct=100*sum(r['gain'] for r in left)/sum(r['left_cost'] for r in left))


def totals(runs,trucks):
    for tags,group in partitions(runs,('arm','orders','policy')):
        paid = [r for r in group if r['status']=='FEASIBLE']
        keys = {r['key'] for r in paid}
        trip = [t for t in trucks if t['arm']==tags['arm'] and t['key'] in keys and int(t['outbound'])]
        def add(col):
            return sum(float(r[col] or 0) for r in paid)
        yield dict(**tags,n=len(group),feasible=len(paid),
                   **{name:add(name) for name in ('objective','transport','packaging','pool','reused',
                                                   'e1_trips','e1_km','e2_km','e2_trips')},
                   truck_loads=len(trip) if trip else None,
                   before_wash=sum(int(t['wash_pending'])>0 for t in trip) if trip else None,
                   at_wash=sum(int(t['just_washed'])>0 for t in trip) if trip else None,
                   post_savings=sum(float(r['pre_truck'])-float(r['objective'])
                                    for r in paid if r.get('pre_truck') is not None),
                   **{c+'_runs':sum(bool(r.get(c)) for r in paid) for c in COUNTERS if c.endswith('accepted')})


def compute(folder):
    runs,trucks = data(folder)
    pairs = list(compare(runs))
    upgrades = list(improvements(runs))
    tables = dict(runs=runs, pairs=pairs, summary=grouped(pairs,('arm','scenario')),
                  changes=upgrades, improvements=grouped(upgrades,('previous','candidate','scenario','policy')),
                  timing=list(timing(runs)), totals=list(totals(runs,trucks)), omit_hub=list(omit(pairs)),
                  losses=[r for r in pairs if r['result']=='loss'], trucks=trucks)
    return {name+'.csv':csv(values) for name,values in tables.items()}


def proofs(folder):
    files = {path.relative_to(folder).as_posix():sha(path) for path in sorted(folder.rglob('*'))
             if path.is_file() and path.suffix in ('.csv','.json','.png')
             and 'evidence' not in path.relative_to(folder).parts}
    names = ('wash_schedule','return_waves','dispatch_v3','compare_reuse','audit_reuse','report_reuse','plot_reuse',
             'development_reuse','check_development_reuse')
    return {'files.json':json_bytes(files),'modules.json':json_bytes({n:source(n) for n in names})}


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--seal',action='store_true')
    args = parser.parse_args()
    if args.seal:
        output_files(args.folder/'evidence',proofs(args.folder),args.check)
        print('Evidence',len(read(args.folder/'evidence/files.json')))
    else:
        output_files(args.folder/'results',compute(args.folder),args.check)
        print(read(args.folder/'acceptance/checks.json'))
