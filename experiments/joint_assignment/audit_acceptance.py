"""Independent replay of the V5 development panel, including missing starts and failed searches."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from tools.data.build_jakarta_v2 import json_bytes, rows
from . import run_acceptance as runner
from .audit_dispatch import check_first, matrices, metrics, trace
from .audit_reuse import csv, ledger, output_files
from .audit_search import measured_job, stage_log
from .common import EPS
from .compare_dispatch import BASE, reference
from .diagnose_acceptance import diagnose
from .run_acceptance import caps, instance, read, require, route, sha, source
from .stable_seed import TRIALS, identity
from .strict_experiment import DATA
from .verify_phase8_caps import check_solution


def ordered_stop_identity(r,q):
    """For diagnosis only. Retain every vehicle and time, sort IDs within a single truck event."""
    trips = [dict(t,events=[dict(e,order_ids=sorted(e['order_ids'])) for e in t['events']])
             for t in r['e1_trips']]
    return identity(dict(r,e1_trips=trips),q)


def missing_start(j, record, p, prior, archive):
    """Only after solving, distinguish a missed route from infeasibility using a V1 witness."""
    log = record['construction']
    d = record['result']['info']['dispatch']
    sites = defaultdict(set)
    mapping = prior['assignment'] if j['policy']=='sequential' else input_assignment(p)
    for o in p.orders:
        sites[o.release_time or 0,o.delivery_window[0]].add(mapping[o.customer])
    line = dict(key=j['key'],repeat=record['repeat'],scenario=j['scenario'],policy=j['policy'],
                orders=j['orders'],cap=j['cap'],status=record['result']['info']['status'],
                source=log.get('fallback'),sites_by_band='|'.join(str(len(sites[k])) for k in sorted(sites)),
                available='|'.join(map(str,log.get('available',[]))),
                recovery=sum(log.get('recovery_attempts',[])),assignment_tried=d.get('assignment_tried',0),
                evaluated=d.get('evaluated',0),seconds=record['wall'],v1_witness=0)
    name = 'routes/'+j['key']+'.json'
    if record['result']['feasible'] or name not in archive:
        return line
    require(sha(BASE/name)==archive[name],name)
    old = read(BASE/name)
    require(old['job']==j,name)
    q = p.with_options(pool_max=j['cap'],free_assignment=j['policy']=='joint')
    if j['policy']=='sequential':
        q = q.assigned(mapping)
    r = old['result']
    if r and r['feasible'] and (q.free_assignment or r['assignment']==mapping):
        a = check_solution(q,r,name)
        require(len(trace(q,r,name))==j['orders'],name)
        line.update(v1_witness=1,v1_objective=a['objective'],v1_pool=r['container_pool_size'],
                    v1_trips=len(r['e1_trips']),v1_sha=archive[name])
    return line


def replay_start(q, j, record):
    log = record['construction']
    info = record['result']['info']
    key = j['key']
    require(log['method']=='v5' and log['waves']==info['dispatch'].get('wave_plans',0)
            and log['source']==record['locked_seed'] and
            log['initial_cost']==info['warm_start_objective'],key)
    require(sum(log['attempts'])==log['waves'] and
            all(0<=a<=b<=c for a,b,c in zip(log['attempts'],log['planned'],TRIALS,strict=True)),key)
    row = dict(initial_id=log['seed_id'],initial_cost=log['initial_cost'],initial_feasible=0,
               seed_source=log['source'],seed_timeout=log.get('timeout'),initial_pool=None,
               layout_id=log.get('layout_id'),wave_plans=log['waves'],final_id=log['final_id'])
    s = log.get('initial')
    if s is None:
        require(log['seed_id'] is None and log['initial_cost'] is None and not log['source'],key)
        return row
    require(identity(s,q)==log['seed_id'] and
            (q.free_assignment or input_assignment(q)==s['assignment']),key)
    fixed = q.assigned(s['assignment'])
    a = audit_solution(fixed,s,repeat=True)
    require(a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles']==2 and
            abs(a['objective']-log['initial_cost'])<EPS and
            a['minimum_pool_for_schedule']==s['container_pool_size']<=j['cap'] and
            len(trace(fixed,s,key))==j['orders'] and record['result']['feasible'] and
            info['objective']<=a['objective']+EPS,key)
    row.update(initial_feasible=1,initial_pool=s['container_pool_size'])
    return row


def replay(rec, j, rep, p, first, code, config):
    key,policy = j['key'],j['policy']
    arm = f'v5_{rep}'
    require(rec['job']==j and rec['repeat']==rep and j['cap']==(p.total*j['labels'][0]+99)//100
            and ('first_sha256' in rec)==(policy=='sequential'), key)
    q = p.with_options(pool_max=j['cap'],free_assignment=(policy=='joint'))
    if policy=='sequential':
        q = q.assigned(first['result']['assignment'])
    r = rec['result']
    info = r['info']
    d = info['dispatch']
    require(info['seed']==config['seed'] and info['free_assignment']==q.free_assignment and
            rec['solver_seconds']==d['search_seconds'] and 0<=d.get('evaluated',0)<=info['iterations'] and
            d['after']==info.get('objective') and (q.free_assignment or d['finalists']<=1),key)
    row = measured_job(rec,j,p,first,code)
    require(row['iterations']+row['first_iterations']<=config['iterations'] and
            row['boxes']==j['boxes'],key)
    row.update(metrics(j,rec,arm),method='v5',repeat=rep,e1_rate=j['e1_rate'],e2_rate=j['e2_rate'],
               on_time=int(rec['wall']<=config['seconds']),assignment='')
    row.update(replay_start(q,j,rec))
    stages = [dict(repeat=rep,key=key,**s) for s in stage_log(rec,config)]
    row.update(after_assignment=stages[0]['objective'],pre_truck=d['pre_truck'],ordered_stop_id='',
               pre_seed_seconds=rec['wall']-rec['first_seconds']-rec['solver_seconds']-d['seed_wall'],
               cutoffs='|'.join(s['stage'] for s in stages if s['reason']!='complete'))
    events = []
    if r['feasible']:
        require(row['final_id']==identity(r,q) and row['final_replay'] and
                (q.free_assignment or r['assignment']==input_assignment(q)) and
                not row['colocated_trips'] and min(row['e1_km'],row['e2_km'])>0,key)
        events = trace(q,r,key)
        require(len(events)==j['orders'] and sum(e['units'] for e in events)==j['boxes'] and
                all(e['clean_ready'] is not None for e in events),key)
        row['assignment'] = '|'.join(r['assignment'][o.customer] for o in p.orders)
        row['ordered_stop_id'] = ordered_stop_identity(r,q)
    else:
        require(not row['final_replay'] and row['final_id'] is None,key)
    return row, events, ledger(arm,j,r), stages


def verify(root):
    config = read(root/'plan.json')
    require(runner.plan(root)==config and config['epsilon']==EPS,'Changed V5 configuration')
    panel = read(root/'panel.json')
    archive = reference()
    groups = defaultdict(list)
    for j in panel['tasks']:
        groups[j['scenario'],j['case']].append(j)
    for rep in (1,2):
        folder = root/f'v5_{rep}'/'routes'
        require({p.stem for p in folder.glob('*.json')}=={j['key'] for j in panel['tasks']},folder)
    tables = defaultdict(list)
    for (level,case),jobs in groups.items():
        job = jobs[0]
        p = instance(job)
        matrices(p,rows(DATA/job['file']))
        require(len(jobs)==12 and all(j['sha256']==job['sha256'] and j['file']==job['file'] for j in jobs)
                and all(p.distance(o.satellite,o.customer)<=min(p.distance(s,o.customer)
                        for s in p.satellites)+EPS for o in p.orders),case)
        first,code = check_first(root,job,p)
        name = caps.first_path(root,job).stem
        prior = first['result']
        events = trace(p.with_options(free_assignment=True),prior,'transport_'+name)
        require(len(events)==p.order_count and sum(e['units'] for e in events)==p.total,case)
        tables['transport'].append(dict(scenario=level,case=case,orders=p.order_count,boxes=p.total,
                    source=panel['archived'].get(name,{}).get('archive','new'),sha=code,
                    wall=first['wall'],iterations=prior['info']['iterations']))
        tables['chains'].extend(dict(arm='freight',**e) for e in events)
        for rep in (1,2):
            for j in jobs:
                record = read(route(root,rep,j))
                row,events,trucks,stages = replay(record,j,rep,p,first,code,config)
                if not row['initial_feasible']:
                    tables['missing_starts'].append(missing_start(j,record,p,prior,archive))
                tables['runs'].append(row)
                tables['chains'].extend(dict(arm=row['arm'],**e) for e in events)
                tables['trucks'].extend(trucks)
                tables['stages'].extend(stages)
    runs = tables['runs']
    require(len(runs)==7560 and len(tables['stages'])==4*len(runs),'Run coverage')
    tables['probe'] = list(diagnose(panel['tasks'],runs))
    checks = dict(tasks=len(runs),first=len(groups),chains=len(tables['chains']),
                  initial=sum(r['initial_feasible'] for r in runs),final=sum(r['final_replay'] for r in runs),
                  status=Counter(r['status'] for r in runs),over_6=sum(not r['on_time'] for r in runs),
                  max_wall=max(r['wall'] for r in runs),
                  max_iterations=max(r['iterations']+r['first_iterations'] for r in runs),
                  seed_timeouts=sum(bool(r['seed_timeout']) for r in runs),
                  stops=Counter(s['reason'] for s in tables['stages']))
    return {name+'.csv':csv(data) for name,data in tables.items()} | {'checks.json':json_bytes(checks)}


def main(root, check):
    from .report_acceptance import report
    output_files(root/'audit',verify(root),check)
    print(read(root/'audit/checks.json'),flush=True)
    output_files(root/'results',report(root),check)
    print(read(root/'results/decision.json'),flush=True)
    files = {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
             if p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(root).parts}
    modules = {n:source(n) for n in ('audit_acceptance','report_acceptance','diagnose_acceptance',
               'plot_acceptance','audit_search','audit_dispatch',
               'audit_reuse','report_search','report_stability','report_dispatch','verify_strict',
               'verify_phase8_caps','verify_phase8_sensitivity','phase8_cap_analysis')}
    output_files(root/'evidence',{'files.json':json_bytes(files),'modules.json':json_bytes(modules)},check)
    print(len(files),'fingerprints verified' if check else 'fingerprints written')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    main(args.folder,args.check)
