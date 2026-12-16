"""Independent replay of both starting and final timetables. No feedback to search."""
import argparse
from collections import Counter, defaultdict
from math import inf
from pathlib import Path

from models.common.no_batch.audit import audit_solution
from tools.data.build_jakarta_v2 import json_bytes, rows
from .audit_dispatch import check_first, check_job, matrices, metrics, trace
from .audit_reuse import csv, ledger, output_files
from .common import EPS
from .compare_stability import (ARMS, PREV, V3, caps, instance, read, require, sha, spec, stable_seed)
from .report_reuse import COUNTERS
from .return_waves import from_result
from .strict_experiment import DATA
from .wash_schedule import retime


def check_start(q, j, rec, arm, prior):
    x = rec['construction']
    key = j['key']
    d = rec['result']['info']['dispatch']
    method,repeat = arm.split('_')
    require(x['method']==method and x['waves']==d.get('wave_plans',0)
            and x['source']==rec['locked_seed'] and
            x['initial_cost']==rec['result']['info'].get('warm_start_objective'),key)
    summary = dict(method=method,repeat=repeat,initial_id=x['seed_id'],final_id=x['final_id'],
                   initial_cost=x['initial_cost'],layout_id=x.get('layout_id'),
                   initial_feasible=0,seed_source=x['source'],seed_timeout=x.get('timeout'),
                   initial_pool=None,counts_met=None,menus=None)
    if method=='v4':
        planned = x['planned']
        trials = x['attempts']
        require(len(trials)==len(planned)==3 and sum(trials)==x['waves'] and
                all(0<=a<=b<=n for a,b,n in zip(trials,planned,stable_seed.TRIALS)),key)
        if 'available' in x:
            require(x['bands']==len(x['available'])==len(x['screened']) and
                    x['target']==[min(48,n) for n in x['available']] and
                    all(0<=i<=t for i,t in zip(x['screened'],x['target'])),key)
            summary['menus'] = '|'.join(map(str,x['screened']))
        summary['counts_met'] = int(not x['timeout'] and bool(x.get('target')) and
                                    x['screened']==x['target'] and planned==trials)
    r = x.get('initial')
    if r is None:
        require(x['seed_id'] is None and x['initial_cost'] is None,key)
        return summary
    require(stable_seed.identity(r,q)==x['seed_id'],key)
    initial = q.with_options(pool_max=j['cap']).assigned(r['assignment'])
    if j['policy']=='sequential':
        require(r['assignment']==prior['assignment'],key)
    audit = audit_solution(initial,r,repeat=True)
    require(audit['valid'] and audit['periodic_replay']['valid'] and audit['periodic_replay']['cycles']==2
            and abs(audit['objective']-x['initial_cost'])<EPS and
            audit['minimum_pool_for_schedule']==r['container_pool_size']<=j['cap'] and
            len(trace(initial,r,key))==50,key)
    require(rec['result']['feasible'] and rec['result']['info']['objective']<=audit['objective']+EPS,key)
    summary.update(initial_feasible=1,initial_pool=r['container_pool_size'])
    return summary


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
        first,code = check_first(folder/ARMS[0],job,p)
        prior = first['result']
        require(prior['feasible'] and code==evidence['sha']==sha(V3/evidence['path']),case)
        stages.append(dict(case=case,sha=code,wall=first['wall'],iterations=prior['info']['iterations']))
        events = trace(p.with_options(free_assignment=True),prior,'transport_'+case)
        chains.extend(dict(arm='freight',**e) for e in events)
        for arm in ARMS:
            sub = folder/arm
            freight = caps.first_path(sub,job)
            require(sha(freight)==code,freight)
            sources[freight.relative_to(folder).as_posix()] = code
            for j in jobs:
                key = j['key']
                path = sub/'routes'/(key+'.json')
                sources[path.relative_to(folder).as_posix()] = sha(path)
                rec = read(path)
                row = check_job(sub,j,p,(first,code),profile=j['profile'],e1_rate=j['e1_rate'])
                require(rec['arm']==arm and rec['job']==j and j['file']==job['file'] and
                        j['cap']==(p.total*j['labels'][0]+99)//100 and
                        row['status'] in ('FEASIBLE','NO_SOLUTION_FOUND'),key)
                r = rec['result']
                d = r['info']['dispatch']
                require(d['reserved']==stable_seed.RESERVE and d['search_seconds']==rec['solver_seconds'] and
                        d['reserved']+rec['first_seconds']+rec['solver_seconds']<=6+1e-6 and
                        d.get('evaluated',0)<=row['iterations'],key)
                row.update(**metrics(j,rec,arm),assignment='',e1_rate=j['e1_rate'],e2_rate=j['e2_rate'])
                row.update({k:d.get(k) for k in COUNTERS})
                row.update(check_start(p,j,rec,arm,prior))
                if row['final_replay']:
                    require(d['pre_truck']+EPS>=d['after'] and abs(d['after']-row['objective'])<EPS and
                            row['final_id']==stable_seed.identity(r,p),key)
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
    require(len(sources)==1260 and all(len(list((folder/a/'routes').glob('*.json')))==280
                                       for a in ARMS),'Incomplete tasks')
    checks = dict(tasks=len(runs),replays=sum(r['final_replay'] for r in runs),chains=len(chains),
                  starts=sum(r['initial_feasible'] for r in runs),first=len(stages),
                  status=Counter(r['status'] for r in runs),max_wall=max(r['wall'] for r in runs))
    tables = dict(runs=runs,transport=stages,trucks=trucks,chains=chains)
    return {n+'.csv':csv(t) for n,t in tables.items()} | {
            'sources.json':json_bytes(sources),'checks.json':json_bytes(checks)}


def diagnose():
    """Re-time both sides of all archived losses without changing any vehicle or visit."""
    hashes = read(PREV/'evidence/files.json')
    def archived(rel):
        path = PREV/rel
        require(sha(path)==hashes[rel],rel)
        return path
    pairs = [r for r in rows(archived('results/pairs.csv')) if r['arm']=='balanced' and r['result']=='loss']
    setbacks = [r for r in rows(archived('results/changes.csv')) if r['policy']=='sequential' and r['result']=='loss']
    require(len(pairs)==32 and len(setbacks)==6,'Unexpected diagnosis panel')
    plan = spec()
    jobs = {j['key']:j for j in plan['tasks']}
    proofs, details = {},[]
    def probe(arm,key):
        rec = read(archived(f'{arm}/routes/{key}.json'))
        job = jobs[key]
        require(rec['job']==job and rec['arm']==arm,key)
        r = rec['result']
        p = instance(job).with_options(pool_max=job['cap']).assigned(r['assignment'])
        val = retime(p,from_result(p,r),100,inf,Counter())
        require(val and val['pool']<=r['container_pool_size'],key)
        w = val['result']
        a = w.pop('audit')
        w['assignment'] = r['assignment']
        require(a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles']==2
                and len(trace(p,w,key))==50 and abs(a['transport_cost']-r['info']['transport_cost'])<EPS,key)
        for layer in ('e1','e2'):
            def shape(solution):
                return Counter((t['vehicle_id'],t.get('satellite_id'),tuple((e['kind'],e.get('site_id'),
                                tuple(e.get('order_ids',[e.get('order_id')]))) for e in t['events']))
                               for t in solution[layer+'_trips'])
            require(shape(w)==shape(r),key)
        proofs[arm+'/'+key] = w
        stats = r['info']['dispatch']
        return dict(original=r['info']['objective'],timed=val['objective'],pool=r['container_pool_size'],
                    timed_pool=val['pool'],trips=len(r['e1_trips']),attempts=stats.get('wave_plans',0),
                    adopted=stats.get('seed_accepted',0),source=rec.get('locked_seed'))

    for kind,block in [('joint_loss',pairs),('locked_setback',setbacks)]:
        for row in block:
            a,b = (('balanced',row['sequential_key']),('balanced',row['joint_key'])) if kind=='joint_loss' else (
                    ('v3',row['key']),('balanced',row['key']))
            left,right = probe(*a),probe(*b)
            require(abs(left['original']-right['original']-float(row['gain']))<EPS,b)
            details.append(dict(group=kind,case=row['case'],pct=row['pct'],left=a[1],right=b[1],
                                changed_orders=row['changed_orders'],initial_gain=row['gain'],
                                retimed_gain=left['timed']-right['timed'],
                                e1_gain=.6592*float(row['e1_km_gain']),e2_gain=.19288*float(row['e2_km_gain']),
                                packaging_gain=row['packaging_gain'],
                                **{'left_'+k:v for k,v in left.items()},**{'right_'+k:v for k,v in right.items()}))
    return {'diagnosis.csv':csv(details),'witnesses.json':json_bytes(proofs)}


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('folder',type=Path)
    cli.add_argument('--check',action='store_true')
    cli.add_argument('--diagnose-only',action='store_true')
    args = cli.parse_args()
    require(read(args.folder/'plan.json')==spec(),'Changed plan')
    target = args.folder/'diagnosis'
    output_files(target,diagnose(),args.check or target.exists())
    print('Verified archived 32 joint losses and 6 sequential setbacks',flush=True)
    if not args.diagnose_only:
        target = args.folder/'audit'
        output_files(target,verify(args.folder),args.check or target.exists())
        print(read(target/'checks.json'))
