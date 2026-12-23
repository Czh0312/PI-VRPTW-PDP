"""Replay the matched experiment, including V4b starts and per-stage V5 invariants."""
import argparse
from collections import Counter, defaultdict
from math import isclose
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes, rows
from .audit_dispatch import check_first, check_job, matrices, metrics, trace
from .audit_recovery import check_recovery
from .audit_reuse import csv, ledger, output_files
from .common import EPS
from .compare_search import V3, caps, instance, read, require, sha, source, spec
from .report_reuse import COUNTERS
from .stable_seed import identity
from .strict_experiment import DATA
from .verify_phase8_caps import check_solution, pressure, truck_stats
from models.common.cycle.assignment import input_assignment


def stage_log(rec, plan):
    key = rec['job']['key']
    info = rec['result']['info']
    d = info['dispatch']
    stages = d['stages']
    require([s['stage'] for s in stages]==['assignment','alns','vans','truck'],key)
    cost = rec['construction']['initial_cost']
    used = 0
    for s in stages:
        require(0<=s['accepted']<=s['tried'] and s['seconds']>=0 and
                s['reason'] in ('complete','deadline','iterations') and
                used<=s['evaluated']<=info['iterations'],key)
        if cost is not None:
            require(s['objective'] is not None and s['objective']<=cost+EPS,key)
        cost,used = s['objective'],s['evaluated']
        require((cost is None)==(s['solution'] is None),key)
    require(0<=d['finalists']<=plan['finalists'] and
            stages[1]['tried']<=plan['alns_steps']*d['finalists'] and
            stages[1]['tried']+used==info['iterations'] and used==info['evaluations'] and
            sum(s['seconds'] for s in stages)<=rec['solver_seconds']+EPS and
            rec['solver_seconds']+rec['first_seconds']+d['seed_wall']<=rec['wall']+EPS and
            d['before']==stages[1]['objective'] and d['pre_truck']==stages[2]['objective'] and
            cost==info.get('objective') and stages[-1]['solution']==rec['construction']['final_id'],key)
    if rec['job']['policy']=='sequential':
        require(d['finalists']<=1,key)
    return stages


def measured_job(rec, j, p, first, code):
    """V5 records elapsed search time, whereas V4b solver_seconds is an allocation.

    Audit the unmodified route even on a missed deadline. Keep feasibility and
    timing compliance separate. Never cap a recorded duration for reporting.
    """
    key,policy = j['key'],j['policy']
    r = rec['result']
    info = r['info']
    prior = first['result'] if policy=='sequential' else None
    charge = first['wall'] if prior else 0.
    paid = prior['info']['iterations'] if prior else 0
    require(rec['policy']==policy and p.order_count==j['orders'] and p.total==j['boxes'] and
            p.cost_profile.hash==j['profile'] and p.objective_mode=='total_cost' and
            p.distance_cost=={'e1':j['e1_rate'],'e2':j['e2_rate']} and
            rec['first_seconds']==charge and 0 < rec['solver_seconds'] <= rec['wall']-charge+EPS and
            info['iterations']<=rec['iteration_limit']==100000-paid,key)
    q = p.with_options(free_assignment=True,pool_max=j['cap'])
    row = dict(key=key,case=j['case'],hub=j['case'].split('_')[0],scenario=j['scenario'],
               policy=policy,orders=j['orders'],seed=j['seed'],cap=j['cap'],pct=j['labels'][0],
               **pressure(q),status=info['status'],reason='',wall=rec['wall'],charge=charge,first_iterations=paid,
               initial_source=rec['locked_seed'],final_replay=0,iterations=info['iterations'],
               evaluations=info['evaluations'],construction_evaluations=rec['locked_evaluations'])
    if prior:
        require(rec['first_sha256']==code and prior['feasible'],key)
        q = q.assigned(prior['assignment'])
        if rec['locked_seed']=='transport':
            require(prior['container_pool_size']<=q.pool_max,key)
    a = check_solution(q,r,key)
    if a is None:
        return dict(row,reason='scheduling')
    mapping = r['assignment']
    require(q.free_assignment or mapping==input_assignment(q),key)
    if prior:
        require(check_solution(q.with_options(free_assignment=True),r,key) is not None,key)
    pool,km = a['minimum_pool_for_schedule'],a['distances']
    freight = j['e1_rate']*km['e1']+j['e2_rate']*km['e2']
    packing = .28*pool+.10*p.total
    require(pool<=j['cap'] and abs(info['objective']-freight-packing)<EPS,key)
    return dict(row,final_replay=1,objective=info['objective'],transport=freight,packaging=packing,
                pool=pool,reused=p.total-pool,e1_km=km['e1'],e2_km=km['e2'],candidates=len(p.satellites),
                active_sites=len(set(mapping.values())),changed_nearest=sum(mapping[o.customer]!=o.satellite
                for o in p.orders),**truck_stats(q,r,mapping))


def checked_record(folder, arm, j, p, first, code, plan):
    key = j['key']
    rec = read(folder/arm/'routes'/(key+'.json'))
    require(rec['arm']==arm and rec['job']==j and j['cap']==(p.total*j['labels'][0]+99)//100,key)
    r = rec['result']
    row = (measured_job(rec,j,p,first,code) if arm.startswith('v5_') else
           check_job(folder/arm,j,p,(first,code),profile=j['profile'],e1_rate=j['e1_rate']))
    row.update(on_time=int(rec['wall']<=plan['seconds']),overrun=max(0.,rec['wall']-plan['seconds']))
    d = r['info']['dispatch']
    require(d['search_seconds']==rec['solver_seconds'] and
            0<=d.get('evaluated',0)<=row['iterations'] and row['status'] in ('FEASIBLE','NO_SOLUTION_FOUND')
            and row['iterations']+row['first_iterations']<=plan['iterations'],key)
    require((j['policy']=='sequential')==('first_sha256' in rec),key)
    row.update(**metrics(j,rec,arm),assignment='',e1_rate=j['e1_rate'],e2_rate=j['e2_rate'])
    row.update({k:d.get(k) for k in COUNTERS})
    prior = first['result']
    row.update(check_recovery(p,j,rec,arm,prior))
    stages = []
    if arm.startswith('v5_'):
        stages = [dict(arm=arm,key=key,policy=j['policy'],**s) for s in stage_log(rec,plan)]
    else:
        require(d['reserved']==.9 and rec['first_seconds']+rec['solver_seconds']+.9<=6+EPS,key)
    events = []
    if row['final_replay']:
        require(d['pre_truck']+EPS>=d['after'] and isclose(d['after'],row['objective'],abs_tol=EPS)
                and row['final_id']==identity(r,p),key)
        q = p.with_options(free_assignment=True,pool_max=j['cap'])
        if j['policy']=='sequential':
            require(prior['assignment']==r['assignment'],key)
            q = q.assigned(prior['assignment'])
        events = trace(q,r,key)
        require(len(events)==50 and not row['colocated_trips'] and row['e1_km']>0 and row['e2_km']>0
                and all(x['clean_ready'] is not None for x in events),key)
        row['assignment'] = '|'.join(r['assignment'][o.customer] for o in p.orders)
    return row,events,ledger(arm,j,r),stages


def verify(folder):
    plan = read(folder/'plan.json')
    from .search_control_run import control_plan
    local = control_plan() if 'control' in plan else spec()
    arms = local['arms']
    require({k for k in local.keys() | plan.keys() if local.get(k)!=plan.get(k)}
            <= {'python','platform','machine'},'Task, solver or budget changed')
    jobs = defaultdict(list)
    for j in plan['tasks']:
        jobs[j['case']].append(j)
    tables = defaultdict(list)
    runs = tables['runs']
    for case,group in jobs.items():
        job = group[0]
        p = instance(job)
        matrices(p,rows(DATA/job['file']))
        f = plan['first'][case]
        first,code = check_first(folder/arms[0],job,p)
        prior = first['result']
        require(prior['feasible'] and code==f['sha']==sha(V3/f['path']),case)
        tables['transport'].append(dict(case=case,sha=code,wall=first['wall'],
                                        iterations=prior['info']['iterations']))
        tables['chains'].extend(dict(arm='freight',**e) for e in
                                trace(p.with_options(free_assignment=True),prior,'transport_'+case))
        for arm in arms:
            require(sha(caps.first_path(folder/arm,job))==code,(arm,case))
            for j in group:
                require(j['file']==job['file'] and j['sha256']==job['sha256'],j['key'])
                row,events,trucks,stages = checked_record(folder,arm,j,p,first,code,plan)
                runs.append(row)
                tables['chains'].extend(dict(arm=arm,**e) for e in events)
                tables['trucks'].extend(trucks)
                tables['stages'].extend(stages)
    require(len(runs)==len(arms)*280 and len(tables['stages'])==2240 and
            all(len(list((folder/arm/'routes').glob('*.json')))==280 for arm in arms),'Missing tasks')
    checks = dict(chains=len(tables['chains']),first=len(jobs))
    for method in plan['methods']:
        batch = [r for r in runs if r['method']==method]
        checks[method] = dict(tasks=len(batch),replays=sum(r['final_replay'] for r in batch),
                              starts=sum(r['initial_feasible'] for r in batch),
                              status=Counter(r['status'] for r in batch),max_wall=max(r['wall'] for r in batch),
                              over_6=sum(r['wall']>6 for r in batch),
                              max_iterations=max(r['iterations']+r['first_iterations'] for r in batch))
    checks['stops'] = Counter(s['reason'] for s in tables['stages'])
    return {n+'.csv':csv(t) for n,t in tables.items()} | {'checks.json':json_bytes(checks)}


def main(folder,check):
    from .report_search import report
    output_files(folder/'audit',verify(folder),check)
    print(read(folder/'audit/checks.json'),flush=True)
    output_files(folder/'results',report(folder),check)
    artifacts = {p.relative_to(folder).as_posix():sha(p) for p in sorted(folder.rglob('*')) if p.is_file()
                 and p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(folder).parts}
    modules = {n:source(n) for n in ('audit_search','report_search','audit_recovery','audit_stability',
                                     'report_stability','audit_dispatch','audit_reuse','report_reuse',
                                     'report_dispatch','verify_strict','verify_phase8_caps','phase8_cap_analysis')}
    output_files(folder/'evidence',{'files.json':json_bytes(artifacts),'modules.json':json_bytes(modules)},check)
    print(len(artifacts),'fingerprints verified' if check else 'fingerprints written')


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('folder',type=Path)
    cli.add_argument('--check',action='store_true')
    args = cli.parse_args()
    main(args.folder,args.check)
