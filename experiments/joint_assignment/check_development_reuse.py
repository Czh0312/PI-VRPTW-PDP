"""Independent development extension audit and all-35-case matched comparisons."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes, rows
from .audit_dispatch import matrices, metrics, trace, check_first, check_job
from .audit_reuse import vet, ledger, csv, output_files
from .compare_reuse import caps, instance, read, require, sha
from .development_reuse import DATA, extension
from .report_reuse import COUNTERS, compare, grouped, improvements, omit, timing, totals, partitions


def check_extension(folder):
    root = folder/'development'
    spec = extension(folder)
    require(spec==read(root/'plan.json'),'Unexpected extension')
    shared = read(root/'freight.json')
    groups = defaultdict(list)
    for j in spec['tasks']:
        groups[j['case']].append(j)
    require(len(groups)==30 and set(groups)==set(shared),'Freight inventory')
    data,chains,trucks,stages,sources = [],[],[],[],{}
    for case,tasks in groups.items():
        job = tasks[0]
        p = instance(job)
        matrices(p,rows(DATA/job['file']))
        first,code = check_first(root,job,p)
        require(code==shared[case] and len(tasks)==8,case)
        sources[caps.first_path(root,job).relative_to(root).as_posix()] = code
        prior = first['result']
        if prior['feasible']:
            events = trace(p.with_options(free_assignment=True),prior,'transport_'+case)
            chains.extend(dict(arm='freight',**x) for x in events)
        stages.append(dict(case=case,sha256=code,status=prior['info']['status'],wall=first['wall'],
                           iterations=prior['info']['iterations']))
        for arm in spec['arms']:
            sub = root/arm
            copy = caps.first_path(sub,job)
            require(code==sha(copy),copy)
            sources[copy.relative_to(root).as_posix()] = code
            for j in tasks:
                key = j['key']
                path = sub/'routes'/(key+'.json')
                sources[path.relative_to(root).as_posix()] = sha(path)
                rec = read(path)
                require(rec['job']==j and rec['arm']==arm and j['file']==job['file'] and
                        j['cap']==(j['labels'][0]*p.total+99)//100,key)
                row = check_job(sub,j,p,(first,code),profile=j['profile'],e1_rate=j['e1_rate'])
                require(row['status'] in ('FEASIBLE','NO_SOLUTION_FOUND'),key)
                row.update(arm=arm,assignment='',e1_rate=j['e1_rate'],e2_rate=j['e2_rate'])
                r = rec['result']
                if r:
                    vet(spec,arm,j,rec)
                    row.update(**metrics(j,rec,arm))
                    row.update({k:r['info']['dispatch'].get(k) for k in COUNTERS})
                else:
                    require(j['policy']=='sequential' and not prior['feasible'],key)
                    row.update(iterations=0)
                if row['final_replay']:
                    actual = p.with_options(free_assignment=True,pool_max=j['cap'])
                    if j['policy']=='sequential':
                        require(r['assignment']==prior['assignment'],key)
                        actual = actual.assigned(prior['assignment'])
                    events = trace(actual,r,key)
                    require(len(events)==50 and not row['colocated_trips'] and row['e1_km']>0 and
                            row['e2_km']>0 and all(e['clean_ready'] is not None for e in events),key)
                    chains.extend(dict(arm=arm,**x) for x in events)
                    row['assignment'] = '|'.join(r['assignment'][o.customer] for o in p.orders)
                    trucks.extend(ledger(arm,j,r))
                data.append(row)
    require(len(data)==480 and len(sources)==570 and
            all(len(list((root/a/'routes').glob('*.json')))==240 for a in ('v2','v3')),'Coverage')
    info = dict(tasks=len(data),first=len(stages),first_feasible=sum(s['status']=='FEASIBLE' for s in stages),
                replays=sum(r['final_replay'] for r in data),chains=len(chains),
                statuses=Counter(r['status'] for r in data),max_wall=max(r['wall'] for r in data))
    return {'runs.csv':csv(data),'transport.csv':csv(stages),'trucks.csv':csv(trucks),'chains.csv':csv(chains),
            'sources.json':json_bytes(sources),'checks.json':json_bytes(info)}


def reductions(records):
    """Same-policy comparisons with one common base for all cost components."""
    for tags,block in partitions(records,('policy','pct')):
        valid = [r for r in block if r['gain'] is not None]
        def total(k):
            return sum(r[k] for r in valid)
        if valid:
            yield dict(**tags,common=len(valid),first_cost=total('left_cost'),last_cost=total('right_cost'),
                       saving=total('gain'),pct_saved=100*total('gain')/total('left_cost'),
                       e1_km=total('e1_km_gain'),e2_km=total('e2_km_gain'),
                       pool=total('pool_gain'),e1_trips=total('e1_trips_gain'),
                       e2_trips=total('e2_trips_gain'),wins=sum(r['result']=='win' for r in valid),
                       ties=sum(r['result']=='tie' for r in valid),losses=sum(r['result']=='loss' for r in valid))


def panels(folder):
    root = folder/'development'/'audit'
    extra = rows(root/'runs.csv')
    trucks = rows(root/'trucks.csv')
    main,main_trucks = [],[]
    index = read(folder/'acceptance/index.json')
    for arm in ('v2','v3'):
        src = folder/arm/'audit/tight50'
        for name,target in [('runs.csv',main),('trucks.csv',main_trucks)]:
            require(sha(src/name)==index[arm+'/tight50'][name],src)
            records = rows(src/name)
            if name=='runs.csv':
                # R01 counters are in the source records, not in the underlying V2 audit schema.
                hashes = read(src/'sources.json')
                for row in records:
                    rel = 'routes/'+row['key']+'.json'
                    path = folder/arm/rel
                    require(sha(path)==hashes[rel],path)
                    d = read(path)['result']['info']['dispatch']
                    row.update({k:d.get(k) for k in COUNTERS})
            target.extend(records)
    for label,records,clocks in [('additional',extra,trucks),('all50',main+extra,main_trucks+trucks)]:
        for r in records:
            for key in COUNTERS:
                if key.endswith('_accepted'):
                    r[key] = int(r.get(key) or 0)
                elif not r.get(key):
                    r[key] = None
        pairs = list(compare(records))
        changes = list(improvements(records))
        require(len(pairs)==len(changes)==len(records)//2,label)
        summary = grouped(pairs,('arm','scenario'))
        same_policy = list(reductions(changes))+list(reductions([dict(r,pct='all') for r in changes]))
        tables = dict(pairs=pairs,summary=summary,changes=changes,upgrade=same_policy,
                      totals=list(totals(records,clocks)),timing=list(timing(records)),
                      omit_hub=list(omit(pairs)))
        yield label,{n+'.csv':csv(t) for n,t in tables.items()}


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    target = args.folder/'development'/'audit'
    output_files(target,check_extension(args.folder),args.check or target.exists())
    print(read(target/'checks.json'))
    for name,files in panels(args.folder):
        target = args.folder/'development'/name
        output_files(target,files,args.check or target.exists())
