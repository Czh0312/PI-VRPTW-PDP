"""Independent custody, costs, clocks and replay for both timed dispatch arms."""
import argparse
from collections import Counter, defaultdict
from math import isclose
from pathlib import Path
from time import monotonic, sleep

from tools.data.build_jakarta_v2 import json_bytes, rows
from .compare_dispatch import BASE, BLOCKS, SECONDS, SEED, caps, instance, plan, read, require, sha
from .verify_strict import DATA, check_first, check_job, csv, matrices, output_files, trace
from .common import EPS


def patterns(r):
    """Separate complete two-order runs from mixed or single-task routes."""
    counts = Counter()
    for t in r['e2_trips']:
        actions = t['events']
        d = [e['order_id'] for e in actions if e['kind']=='d']
        b = [e['order_id'] for e in actions if e['kind']=='p']
        shape = ''.join(e['kind'] for e in actions)
        if len(d)==2 and set(d)==set(b) and len(b)==2 and shape in ('dpdp','ddpp'):
            counts[shape] += 1
        elif d==b and len(d)==1:
            counts['single'] += 1
        else:
            counts['other'] += 1
    return {k:counts[k] for k in ('dpdp','ddpp','single','other')}


def metrics(job, record, arm):
    info = record['result']['info']
    extra = info.get('dispatch',{})
    if arm=='v2':
        require(extra and extra['search_seconds']==record['solver_seconds'] and
                0<record['solver_seconds']+extra['reserved']<=SECONDS-record['first_seconds']+1e-6
                and extra.get('evaluated',0)<=info['iterations'],job['key'])
        if extra.get('after') is not None:
            require(abs(extra['after']-info['objective'])<EPS and
                    extra['before']+EPS>=extra['after'],job['key'])
    require(info['seed']==SEED and info['objective_mode']=='total_cost' and
            info['free_assignment']==(job['policy']=='joint') and not info['proven_infeasible']
            and not info['proven_optimal'],job['key'])
    return dict(arm=arm,solver_s=record['solver_seconds'],wall_delta=record['wall']-SECONDS,
                remaining_iterations=record['iteration_limit']-info['iterations'],
                before=extra.get('before'),after=extra.get('after'),refine_s=extra.get('refine_wall'),
                dispatch_evaluations=extra.get('evaluated',0),
                **{k:extra.get(k,0) for k in ('vans_accepted','rebuild_accepted','exchange_accepted',
                                              'assignment_accepted','replenish_accepted')},
                **patterns(record['result']))


def audit_block(root,spec,arm,jobs,deadline):
    audit,stages,ledger,logs = [],[],[],{}
    batches = defaultdict(list)
    for j in jobs:
        batches[j['case']].append(j)
    for case,items in batches.items():
        job = items[0]
        p = instance(job)
        matrices(p,rows(DATA/job['file']))
        first,code = check_first(root,job,p)
        rel = caps.first_path(root,job).relative_to(root).as_posix()
        require(first['result']['feasible'] and code==spec['first'][rel]==sha(BASE/rel),rel)
        logs[rel]=code
        label = 'transport_'+job['scenario']+'_'+case
        prior = first['result']
        steps = trace(p.with_options(free_assignment=True),prior,label)
        stages.append(dict(key=label,sha256=code,charge=first['wall'],iterations=prior['info']['iterations'],
                           case=case,orders=len(steps),**patterns(prior)))
        ledger.extend(steps)
        for j in items:
            k = j['key']
            path = root/'routes'/(k+'.json')
            while not path.exists() and monotonic()<deadline:
                sleep(1)
            logs[path.relative_to(root).as_posix()] = sha(path)
            record = read(path)
            require(j==record['job'] and j['scenario']==job['scenario'] and j['file']==job['file']
                    and j['cap']==(j['labels'][0]*p.total+99)//100 and j['seconds']==SECONDS, k)
            row = check_job(root,j,p,(first,code),profile=j['profile'],e1_rate=j['e1_rate'])
            require(row['status'] in ('FEASIBLE','NO_SOLUTION_FOUND') and
                    isclose(row['charge'],first['wall'] if j['policy']=='sequential' else 0.),k)
            row.update(**metrics(j,record,arm),assignment='',e1_rate=j['e1_rate'],e2_rate=j['e2_rate'])
            r = record['result']
            if row['final_replay']:
                free = j['policy']=='joint'
                actual = p.with_options(free_assignment=free,pool_max=j['cap'])
                if not free:
                    require(r['assignment']==prior['assignment'],k)
                    actual = actual.assigned(prior['assignment'])
                handoffs = trace(actual,r,k)
                require(len(handoffs)==len(p.orders) and all(x['clean_ready'] is not None for x in handoffs)
                        and not row['colocated_trips'] and row['e1_km']>0 and row['e2_km']>0,k)
                row['assignment'] = '|'.join(r['assignment'][o.customer] for o in p.orders)
                ledger.extend(handoffs)
            audit.append(row)
    require(len(audit)==len(jobs) and len(logs)==len(audit)+len(stages),arm)
    counts = dict(arm=arm,tasks=len(audit),status=Counter(r['status'] for r in audit),
                  first=len(stages),order_routes=len(ledger),replays=sum(r['final_replay'] for r in audit),
                  units=sum(r['units'] for r in ledger),max_wall=max(r['wall'] for r in audit))
    return {'runs.csv':csv(audit),'chains.csv':csv(ledger),'transport.csv':csv(stages),
            'sources.json':json_bytes(logs),'checks.json':json_bytes(counts)}


def blocks(spec):
    for level,n in BLOCKS:
        tasks = [j for j in spec['tasks'] if (j['scenario'],j['orders'])==(level,n)]
        for arm in ('v2','repeat') if level=='tight' else ('v2',):
            yield arm,level+str(n),tasks


def verify(folder,wait_seconds,check):
    spec = read(folder/'plan.json')
    require(spec==plan(),'Changed inputs or solver')
    deadline = monotonic()+wait_seconds
    hashes = {}
    for arm,block,jobs in blocks(spec):
        root = folder/arm
        files = audit_block(root,spec,arm,jobs,deadline)
        dest = root/'audit'/block
        output_files(dest,files,check or dest.exists())
        hashes[arm+'/'+block] = {name:sha(dest/name) for name in files}
        print(block,files['checks.json'].decode().strip().replace('\n',' '),flush=True)
    for arm,n in [('v2',1020),('repeat',120)]:
        require(len(list((folder/arm/'routes').glob('*.json')))==n,arm)
    dest = folder/'index'
    output_files(dest,{'audit.json':json_bytes(hashes)},check or dest.exists())


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--wait-seconds',type=int,default=0)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    verify(args.folder,args.wait_seconds,args.check)
