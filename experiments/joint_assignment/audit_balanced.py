"""Independent two-cycle checks for the layout-clock experiment."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes
from .audit_dispatch import check_first, check_job, matrices, metrics, trace
from .audit_reuse import csv, ledger, output_files
from .check_development_reuse import DATA, reductions, rows
from .common import EPS
from .compare_balanced import ARMS, V3, caps, instance, read, require, sha, source, spec, solver
from .report_reuse import COUNTERS, compare, deltas, grouped, partitions, timing, totals


def verify(folder):
    settings = spec()
    require(settings==read(folder/'plan.json'),'Changed comparison')
    tasks = defaultdict(list)
    for j in settings['tasks']:
        tasks[j['case']].append(j)
    sources,runs,trucks,chains,stages = {},[],[],[],[]
    for case,jobs in tasks.items():
        job = jobs[0]
        p = instance(job)
        matrices(p,rows(DATA/job['file']))
        evidence = settings['first'][case]
        first,code = check_first(folder/'v3',job,p)
        prior = first['result']
        require(prior['feasible'] and code==evidence['sha']==sha(V3/evidence['path']),case)
        stages.append(dict(case=case,sha=code,wall=first['wall'],iterations=prior['info']['iterations']))
        events = trace(p.with_options(free_assignment=True),prior,'transport_'+case)
        chains.extend(dict(arm='freight',**x) for x in events)
        for arm in ARMS:
            sub = folder/arm
            freight = caps.first_path(sub,job)
            require(sha(freight)==code,freight)
            sources[freight.relative_to(folder).as_posix()] = code
            for j in jobs:
                key = j['key']
                path = sub/'routes'/(key+'.json')
                sources[path.relative_to(folder).as_posix()] = sha(path)
                obj = read(path)
                row = check_job(sub,j,p,(first,code),profile=j['profile'],e1_rate=j['e1_rate'])
                require(obj['arm']==arm and obj['job']==j and j['seed']==42 and j['seconds']==6 and
                        j['cap']==(p.total*j['labels'][0]+99)//100 and
                        row['status'] in ('FEASIBLE','NO_SOLUTION_FOUND'),key)
                r = obj['result']
                d = r['info']['dispatch']
                require(d['reserved']==solver.RESERVE and d['search_seconds']==obj['solver_seconds'] and
                        d['reserved']+obj['first_seconds']+obj['solver_seconds']<=6+1e-6 and
                        d.get('evaluated',0)<=row['iterations'],key)
                row.update(**metrics(j,obj,arm),assignment='',e1_rate=j['e1_rate'],e2_rate=j['e2_rate'])
                row.update({k:d.get(k) for k in COUNTERS})
                if row['final_replay']:
                    require(d['pre_truck']+EPS>=d['after'] and abs(d['after']-row['objective'])<EPS,key)
                    check = p.with_options(free_assignment=True,pool_max=j['cap'])
                    if j['policy']=='sequential':
                        require(prior['assignment']==r['assignment'],key)
                        check = check.assigned(prior['assignment'])
                    events = trace(check,r,key)
                    require(len(events)==50 and not row['colocated_trips'] and row['e1_km']>0 and
                            row['e2_km']>0 and all(x['clean_ready'] is not None for x in events),key)
                    chains.extend(dict(arm=arm,**e) for e in events)
                    row['assignment'] = '|'.join(r['assignment'][o.customer] for o in p.orders)
                    trucks.extend(ledger(arm,j,r))
                runs.append(row)
    require(len(sources)==630 and all(len(list((folder/a/'routes').glob('*.json')))==280
                                      for a in ARMS),'Incomplete tasks')
    checks = dict(tasks=len(runs),replays=sum(r['final_replay'] for r in runs),chains=len(chains),
                  first=len(stages),status=Counter(r['status'] for r in runs),
                  max_wall=max(r['wall'] for r in runs))
    tables = dict(runs=runs,transport=stages,trucks=trucks,chains=chains)
    return {n+'.csv':csv(t) for n,t in tables.items()} | {
            'sources.json':json_bytes(sources),'checks.json':json_bytes(checks)}


def summarize(folder):
    src = folder/'audit'
    data = rows(src/'runs.csv')
    require(len(data)==560 and all(sha(folder/f)==h for f,h in read(src/'sources.json').items()),'Audit')
    for r in data:
        for k in COUNTERS:
            if k.endswith('_accepted'):
                r[k] = int(r.get(k) or 0)
            elif not r.get(k):
                r[k] = None
    effects,screen = [],[]
    for tags,block in partitions(data,('key','case','hub','orders','scenario','policy','pct','cap')):
        by = {r['arm']:r for r in block}
        require(len(block)==2 and set(by)==set(ARMS),tags)
        a,b = by['v3'],by['balanced']
        require(a['charge']==b['charge'] and a['first_iterations']==b['first_iterations'],tags)
        diff = deltas(a,b)
        if tags['policy']=='sequential' and diff['gain'] is not None:
            require(diff['changed_orders']==0,tags)
        effects.append(dict(**tags,**diff))
    for tags,block in partitions(data,('arm','policy')):
        screen.append(dict(**tags,n=len(block),no_wave_trial=sum(not r['wave_plans'] for r in block),
                           seed_adopted=sum(r['seed_accepted']>0 for r in block),
                           avg_seed_s=sum(float(r['seed_wall']) for r in block)/len(block)))
    pairs = list(compare(data))
    tables = dict(pairs=pairs,summary=grouped(pairs,('arm','scenario')),
                  changes=effects,upgrade=list(reductions(effects))+list(reductions(
                      [dict(r,pct='all') for r in effects])),
                  totals=list(totals(data,rows(src/'trucks.csv'))),timing=list(timing(data)),screen=screen)
    return {k+'.csv':csv(t) for k,t in tables.items()}


def evidence(folder):
    files = {p.relative_to(folder).as_posix():sha(p) for p in sorted(folder.rglob('*'))
             if p.is_file() and p.suffix in ('.json','.csv') and
             'evidence' not in p.relative_to(folder).parts}
    modules = {k:source(k) for k in ('balanced_reuse','compare_balanced','audit_balanced')}
    return {'files.json':json_bytes(files),'modules.json':json_bytes(modules)}


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    for name,build in [('audit',verify),('results',summarize),('evidence',evidence)]:
        target = args.folder/name
        output_files(target,build(args.folder),args.check or target.exists())
    print(read(args.folder/'audit/checks.json'))
    print('Evidence',len(read(args.folder/'evidence/files.json')))
