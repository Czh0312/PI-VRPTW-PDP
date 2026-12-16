"""Independent audit of V4b and replay of V4 construction failures. No selection across batches."""
import argparse
from collections import Counter, defaultdict
from heapq import nsmallest
from itertools import product
from math import inf
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import stable_seed as base
from .audit_dispatch import check_first, check_job, matrices, metrics, trace
from .audit_reuse import csv, ledger, output_files
from .audit_stability import check_start
from .common import EPS
from .compare_recovery import (ARMS, V3, caps, instance, read, recovery_seed, require, sha, source, spec)
from .compare_stability import spec as original
from .report_reuse import COUNTERS, compare, grouped, timing, totals
from .report_stability import repeat_pairs, stability
from .strict_experiment import DATA
from .wash_schedule import fit, project

V4 = V3.parent/'m6_strict_v4_20261216'


def check_recovery(q,j,rec,arm,prior):
    row = check_start(q,j,rec,arm,prior)
    log = rec['construction']
    key = j['key']
    tries,planned = log['attempts'],log['planned']
    require(len(tries)==len(planned)==3 and sum(tries)==log['waves'] and
            all(0<=a<=b<=n for a,b,n in zip(tries,planned,base.TRIALS)),key)
    if 'target' in log:
        require(log['bands']==len(log['screened'])==len(log['available']) and
                log['target']==[min(n,48) for n in log['available']] and
                all(0<=a<=b for a,b in zip(log['screened'],log['target'])),key)
        row['menus'] = '|'.join(map(str,log['screened']))
    row['counts_met'] = int(bool(log.get('target')) and log['target']==log['screened'] and
                            not log['timeout'] and tries==planned)
    attempts = log.get('recovery_attempts',[])
    ok = log.get('recovery_ok',0)
    require(0<=ok<=len(attempts)<=recovery_seed.MAX_MAPS and
            all(0<=n<=recovery_seed.PER_MAP for n in attempts) and
            (log['source']=='recovery')==(ok>0) and
            (not ok or row['initial_feasible']) and
            sum(attempts)<=rec['result']['info']['dispatch'].get('evaluated',0),key)
    if 'recovery_attempts' in log:
        require(not rec['result']['info']['dispatch'].get('seed_accepted',0) and
                log['source'] in (None,'recovery'),key)
    row.update(recovery_used=int('recovery_attempts' in log),recovery_states=sum(attempts),
               recovery_cutoff=int(log.get('recovery_cutoff',False)),recovery_ok=ok)
    return row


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
                require(d['reserved']==base.RESERVE and d['search_seconds']==rec['solver_seconds'] and
                        d['reserved']+rec['first_seconds']+rec['solver_seconds']<=6+1e-6 and
                        d.get('evaluated',0)<=row['iterations'],key)
                row.update(**metrics(j,rec,arm),assignment='',e1_rate=j['e1_rate'],e2_rate=j['e2_rate'])
                row.update({k:d.get(k) for k in COUNTERS})
                row.update(check_recovery(p,j,rec,arm,prior))
                if row['final_replay']:
                    require(d['pre_truck']+EPS>=d['after'] and abs(d['after']-row['objective'])<EPS and
                            row['final_id']==base.identity(r,p),key)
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
    checks = dict(tasks=len(runs),recovered=sum(r["seed_source"]=="recovery" for r in runs),
                  replays=sum(r['final_replay'] for r in runs),chains=len(chains),
                  starts=sum(r['initial_feasible'] for r in runs),first=len(stages),
                  status=Counter(r['status'] for r in runs),max_wall=max(r['wall'] for r in runs))
    tables = dict(runs=runs,transport=stages,trucks=trucks,chains=chains)
    return {n+'.csv':csv(t) for n,t in tables.items()} | {
            'sources.json':json_bytes(sources),'checks.json':json_bytes(checks)}


def diagnose():
    """Rebuild each missing V4 start, retaining every failed trial in the counts."""
    require(sha(V4/'evidence/files.json')=='3fe0dd1cafd2fc5f63bb0fa6bc06a07412dc15b3393507d6d5fdba6036954d35'
            and original()==read(V4/'plan.json'),'Previous V4 run')
    hashes = read(V4/'evidence/files.json')
    require(hashes['results/repeats.csv']==sha(V4/'results/repeats.csv'),'Prior panel')
    empty = {r['key'] for r in rows(V4/'results/repeats.csv') if r['method']=='v4' and r['both_empty']=='1'}
    require(len(empty)==18,'Missing tasks changed')
    for j in original()['tasks']:
        key = j['key']
        if key not in empty:
            continue
        q = instance(j).with_options(pool_max=j['cap'],free_assignment=True)
        ledger = defaultdict(list)
        for o in q.orders:
            ledger[o.release_time or 0,o.delivery_window[0]].append(o)
        menus = base.screen(q,[ledger[k] for k in sorted(ledger)],inf,{})
        for arm in ('v4_1','v4_2'):
            rel = f'{arm}/routes/{key}.json'
            require(sha(V4/rel)==hashes[rel],key)
            proof = read(V4/rel)['construction']
            require(not proof['seed_id'] and proof['layout_id']==base.signature(menus) and
                    proof['attempts']==list(base.TRIALS),key)
        counts = Counter()
        plans = nsmallest(base.MAX_PAIRS,product(*menus),key=lambda plan:sum(item[0] for item in plan))
        for i,plan in enumerate(plans[:max(base.TRIALS)]):
            bands = [routes for _,routes in plan]
            mapping = {q.order_map[oid].customer:s for band in bands for route in band for s,ids in route for oid in ids}
            fixed = q.assigned(mapping)
            for k,(mode,flip) in enumerate(base.MODES):
                if i>=base.TRIALS[k]:
                    continue
                st = base.build(fixed,bands,mode,flip)
                if st is None:
                    counts['van_failed'] += 1
                    continue
                calendar = project(fixed,st)
                if calendar is None:
                    counts['projection_failed'] += 1
                    continue
                if fit(calendar,j['cap'],q.operating_policy.cleaning_duration,inf) is None:
                    counts['stock_failed'] += 1
                    continue
                require(not base.retime(fixed,st,100000,inf,Counter()),key)
                counts['decode_failed'] += 1
        require(sum(counts.values())==sum(base.TRIALS),key)
        yield dict(key=key,case=j['case'],pct=j['labels'][0],
                   **{k:counts[k] for k in ('van_failed','projection_failed','stock_failed','decode_failed')})


def report(folder):
    runs = rows(folder/'audit/runs.csv')
    for row in runs:
        for field in COUNTERS:
            if field.endswith('accepted'):
                row[field] = int(row[field] or 0)
        row['pre_truck'] = row['pre_truck'] or None
    pairs = list(compare(runs))
    repeats = list(repeat_pairs(runs))
    require(len(runs)==560 and len(pairs)==len(repeats)==280,'Missing jobs')
    summary = grouped(pairs+[dict(p,arm='v4b') for p in pairs],('arm','scenario'))
    cases = list(diagnose())
    by = {r['key']:r for r in repeats}
    for r in cases:
        trials = [x for x in runs if x['key']==r['key']]
        r.update(recovered=sum(x['seed_source']=='recovery' for x in trials),
                 same_start=by[r['key']]['same_start'],abs_delta=by[r['key']].get('abs_delta'))
    data = dict(pairs=pairs,repeats=repeats,summary=summary,stability=list(stability(repeats)),
                timing=list(timing(runs)),totals=list(totals(runs,rows(folder/'audit/trucks.csv'))),
                diagnosis=cases)
    return {name+'.csv':csv(table) for name,table in data.items()}


def main(folder,check):
    output_files(folder/'audit',verify(folder),check)
    print(read(folder/'audit/checks.json'),flush=True)
    output_files(folder/'results',report(folder),check)
    data = {p.relative_to(folder).as_posix():sha(p) for p in sorted(folder.rglob('*')) if p.is_file()
            and p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(folder).parts}
    modules = {n:source(n) for n in ('stable_seed','compare_stability','audit_stability','report_stability',
                                    'recovery_seed','compare_recovery','audit_recovery')}
    output_files(folder/'evidence',{'files.json':json_bytes(data),'modules.json':json_bytes(modules)},check)
    print(len(data),'evidence files')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    main(args.folder,args.check)
