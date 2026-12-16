"""Pair by task, preserve losses, and separate assignment gains from solver improvements."""
import argparse
from collections import Counter
from pathlib import Path
from statistics import fmean

from tools.data.build_jakarta_v2 import json_bytes, rows
from .audit_dispatch import blocks, csv, output_files
from .compare_dispatch import plan, read, require, sha
from .capacity_dispatch import supplement
from .common import EPS
from .phase8_cap_analysis import compared, groups, partitions, summary

METRICS = ('e1_km','e2_km','transport','packaging','pool','ddpp','dpdp','e1_trips','e2_trips')


def deltas(a,b):
    comparison = compared(a,b)
    valid = comparison['gain'] is not None
    change = {k+'_gain':float(a[k])-float(b[k]) if valid else None for k in METRICS}
    diff = None
    if valid:
        x,y = a['assignment'].split('|'),b['assignment'].split('|')
        require(len(x)==len(y)==int(a['orders']),a['key'])
        diff = sum(i!=j for i,j in zip(x,y))
        require(abs(change['transport_gain']+change['packaging_gain']-comparison['gain'])<EPS,a['key'])
    return dict(**comparison,**change,changed_orders=diff)


def compare(records):
    for tags,block in partitions(records,('arm','scenario','case','orders','hub','pct','cap')):
        lookup = {r['policy']:r for r in block}
        require(len(block)==2 and set(lookup)=={'sequential','joint'},tags)
        a,b=lookup['sequential'],lookup['joint']
        yield dict(**tags,**deltas(a,b),sequential_key=a['key'],joint_key=b['key'])


def upgrade(records):
    for tags,block in partitions(records,('key','scenario','case','orders','hub','policy','pct','cap')):
        by = {r['arm']:r for r in block}
        require(len(by)==len(block) and {'archive','v2'}<=set(by),tags)
        for left,right in [('archive','v2'),('archive','repeat'),('repeat','v2'),
                           ('v2','sync'),('repeat','sync'),('archive','sync')]:
            if left not in by or right not in by:
                continue
            values = deltas(by[left],by[right])
            if tags['policy']=='sequential' and values['gain'] is not None:
                require(values['changed_orders']==0,tags)
            yield dict(**tags,previous=left,candidate=right,**values)


def report(records,dimensions):
    for tags,block in partitions(records,dimensions):
        for label,value,g in groups(block):
            ok=[r for r in g if r['gain'] is not None]
            def total(key):
                return sum(r[key] for r in ok)
            yield dict(**tags,group=label,value=value,**summary(g),previous_cost=total('left_cost'),
                       candidate_cost=total('right_cost'),same_assignment=sum(r['changed_orders']==0 for r in ok),
                       loss_same_assignment=sum(r['changed_orders']==0 and r['result']=='loss' for r in ok),
                       **{k+'_gain':total(k+'_gain') for k in METRICS})


def timing(data):
    for tag,block in partitions(data,('arm','scenario','policy')):
        wall=[float(r['wall']) for r in block]
        yield dict(**tag,n=len(block),feasible=sum(int(r['final_replay']) for r in block),
                   avg_wall=fmean(wall),max_wall=max(wall),min_wall=min(wall),
                   over_6=sum(t>6 for t in wall),over_6_1=sum(t>6.1 for t in wall),
                   mean_charge=fmean(float(r['charge']) for r in block),
                   max_iterations=max(int(r['iterations'])+int(r['first_iterations']) for r in block),
                   **{k:sum(int(r.get(k) or 0)>0 for r in block) for k in
                      ('vans_accepted','rebuild_accepted','exchange_accepted','assignment_accepted',
                       'replenish_accepted','wait_accepted','clean_seed_accepted')})


def load(folder,preview=False):
    spec = read(folder/'plan.json')
    require(spec==plan(),'Changed solver')
    checkpoints = [('sync',f'tight{n}',[j for j in spec['tasks'] if j['scenario']=='tight'
                                        and j['orders']==n]) for n in (50,20,7)]
    if not preview:
        require(supplement(folder)==read(folder/'sync/plan.json'),'Follow-up changed')
        index = read(folder/'index/audit.json')
    archive = rows(folder/'diagnosis/archive.csv')
    selected = {r['key']:r for r in archive}
    actual,counts = [],[]
    for arm,name,jobs in list(blocks(spec))+checkpoints:
        root = folder/arm
        src = root/'audit'/name
        if preview and not (src/'checks.json').is_file():
            continue
        if not preview and arm!='sync':
            require(all(sha(src/k)==code for k,code in index[arm+'/'+name].items()),src)
        logs = read(src/'sources.json')
        require(all(sha(root/k)==v for k,v in logs.items()),src)
        counts.append(dict(block=name,**read(src/'checks.json')))
        part = rows(src/'runs.csv')
        require({r['key'] for r in part}=={j['key'] for j in jobs},src)
        profiles = {j['key']:j['profile'] for j in jobs}
        for row in part:
            # check_job verified this profile against the loaded instance in audit_dispatch.
            row['profile'] = profiles[row['key']]
            old = selected[row['key']]
            require(all(row[k]==old[k] for k in ('seed','orders','cap','pct','case','policy','scenario',
                                                 'first_iterations','charge','profile')),row['key'])
            if arm=='sync':
                raw = read(root/'routes'/(row['key']+'.json'))
                ext = raw['result']['info']['dispatch']
                require(ext['search_seconds']==raw['solver_seconds'] and
                        raw['first_seconds']+raw['solver_seconds']+ext['reserved']<=6+1e-6 and
                        ext.get('evaluated',0)<=int(row['iterations']),row['key'])
                if ext.get('before') is not None:
                    require(abs(ext['after']-float(row['objective']))<EPS and
                            ext['before']+EPS>=ext['after'],row['key'])
                for k in ('wait_accepted','clean_seed_accepted'):
                    row[k] = ext.get(k,0)
            if arm=='v2':
                actual.append(old)
            actual.append(row)
    if not preview:
        require(Counter(r['arm'] for r in actual)==dict(archive=1020,v2=1020,repeat=120,sync=120),'Panel')
    return actual,counts


def compute(folder,preview=False):
    data,counts = load(folder,preview)
    pairs = list(compare(data))
    effects = list(upgrade(data))
    checks = dict(tasks=Counter(r['arm'] for r in data),feasible=Counter(r['arm'] for r in data
                  if r['status']=='FEASIBLE'),order_checks=sum(r['order_routes'] for r in counts),
                  replays=sum(r['replays'] for r in counts),first_replays=sum(r['first'] for r in counts))
    def by_cap(group,cols):
        return list(report(group,(*cols,'pct')))+list(report([dict(r,pct='all') for r in group],(*cols,'pct')))
    return dict(runs=data,pairs=pairs,summary=by_cap(pairs,('arm','scenario')),
                changes=effects,improvements=by_cap(effects,('previous','candidate','scenario','policy')),
                timing=list(timing(data)),losses=[r for r in pairs if r['result']=='loss']),checks


def evidence(folder):
    files = {f.relative_to(folder).as_posix():sha(f) for f in sorted(folder.rglob('*'))
             if f.is_file() and 'evidence' not in f.relative_to(folder).parts and
             f.suffix in ('.csv','.json','.png')}
    paths = ('dispatch_v2','compare_dispatch','audit_dispatch','capacity_dispatch',
             'diagnose_dispatch','report_dispatch','plot_dispatch')
    from tools.data.build_jakarta_v2 import digest
    code = {n:digest(Path(__file__).with_name(n+'.py').read_text(encoding='utf8').encode()) for n in paths}
    return {'files.json':json_bytes(files),'modules.json':json_bytes(code)}


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--preview',action='store_true')
    parser.add_argument('--seal',action='store_true')
    args = parser.parse_args()
    if args.seal:
        files = evidence(args.folder)
        output_files(args.folder/'evidence',files,args.check)
        print('Evidence:',len(read(args.folder/'evidence/files.json')))
    else:
        tables,info = compute(args.folder,args.preview)
        print(info)
        if not args.preview:
            output_files(args.folder/'results',{k+'.csv':csv(t) for k,t in tables.items()} |
                         {'checks.json':json_bytes(info)},args.check)
