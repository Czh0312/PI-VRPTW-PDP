"""Independent two-period and per-order strict network acceptance, including paid first stages."""
import argparse
from collections import Counter, defaultdict
from math import isclose
from pathlib import Path
from time import monotonic, sleep

from models.common.cycle.assignment import input_assignment, validate_assignment
from tools.data.build_jakarta_v2 import json_bytes
from .common import EPS, replay
from .strict_experiment import (SEED, SECONDS, DATA, caps, instance, plan, read, require, sha,
                                strict_network)
from .strict_inputs import matrices, rows
from .verify_phase8_caps import check_first, check_job, output_files
from .verify_phase8_sensitivity import csv


def trace(p, r, key):
    """Recover custody by order. Batch M5 collects by van-unload cutoff, not delivery batch."""
    home = input_assignment(p)
    mapping = validate_assignment(p,r.get('assignment',home))
    require(p.free_assignment or mapping==home,(key,'Fixed site changed'))
    day = p.operating_policy
    batches = r.get('order_batch_assignment',{})
    single = p.model_number<=4
    six = p.model_number==6
    full, empty, order_events = {}, {}, {}
    aggregate = defaultdict(list)
    for t in r['e2_trips']:
        s = t['satellite_id']
        require(s in p.satellites and s!=p.depot and t['events'],(key,'Van must leave a satellite'))
        previous, now = s,t['departure']
        for e in t['events']:
            oid,k = e['order_id'],e['kind']
            require(oid in p.order_map and (oid,k) not in order_events and
                    k in (('d','p') if p.reusable else ('d',)), (key,'Van event'))
            o = p.order_map[oid]
            require(mapping[o.customer]==s and p.network.nodes[o.customer].type=='c' and
                    e.get('quantity',o.count)==o.count and 'site_id' not in e and
                    e['start']>=now+p.travel(previous,o.customer),(key,'Wrong van, stop or time'))
            order_events[oid,k]=(t,e)
            previous,now=o.customer,e['start']+o.service_time
            if not six:
                if k=='d':
                    b=o.batch if single else batches[oid]
                else:
                    b=o.batch if single else next((bid for bid,cutoff in sorted(
                        r['batch_cutoffs'].items(), key=lambda x:x[1]) if t['return_complete']<=cutoff),None)
                require(b is not None,(key,'No return batch',oid))
                aggregate[s,b,k].append(oid)
        require(t['return_complete']>=now+p.travel(previous,s)+day.e2_return_unload_time,(key,'Van return'))
    for t in r['e1_trips']:
        previous,now=p.depot,t['departure']
        require(t['events'] and 'satellite_id' not in t,(key,'Truck must leave depot'))
        for e in t['events']:
            s,k=e['site_id'],e['kind']
            require(s in p.satellites and s!=p.depot and 'order_id' not in e and
                    k in (('d','p') if p.reusable else ('d',)) and
                    e['start']>=now+p.travel(previous,s),(key,'Truck at non-site or impossible travel'))
            ids = e['order_ids'] if six else aggregate.pop((s,t['batch_id'],k),[])
            require(ids and e['quantity']==sum(p.order_map[i].count for i in ids),(key,'Broken handoff',s,k))
            target=full if k=='d' else empty
            for i in ids:
                require(i not in target and mapping[p.order_map[i].customer]==s,(key,'Warehouse mismatch',i))
                target[i]=t,e
            now,previous=e['start']+p.service(s),s
        require(t['return_complete']>=now+p.travel(previous,p.depot)+day.depot_return_unload_time,
                (key,'Truck return'))
    expected=set(p.order_map)
    require(not aggregate and set(full)==expected and set(empty)==(expected if p.reusable else set())
            and len(order_events)==len(expected)*(2 if p.reusable else 1),(key,'Incomplete coverage'))
    lines=[]
    for o in p.orders:
        s=mapping[o.customer]
        truck,a=full[o.id]
        van,b=order_events[o.id,'d']
        issued=truck.get('loading_start',truck['departure']-day.e1_load_time)
        require(issued>=o.release_time and a['start']+p.service(s)<=van['departure']-day.e2_dispatch_prep_time,
                (key,'Full-box handoff',o.id))
        line=dict(key=key,order=o.id,customer=o.customer,site=s,units=o.count,
                  truck_out=truck['trip_id'],van_out=van['trip_id'],issued=issued,
                  site_ready=a['start']+p.service(s),delivered=b['start']+o.service_time,
                  van_back=None,truck_back=None,collection=None,site_return=None,truck_pickup=None,
                  depot_return=None,clean_ready=None)
        if p.reusable:
            van,c=order_events[o.id,'p']
            truck,d=empty[o.id]
            ready=truck['return_complete']+day.cleaning_duration
            require(line['delivered']+o.min_use_time<=c['start'] and van['return_complete']<=d['start']
                    and ready<=day.cycle_end,(key,'Empty-box handoff',o.id))
            line.update(van_back=van['trip_id'],truck_back=truck['trip_id'],collection=c['start'],
                        site_return=van['return_complete'],truck_pickup=d['start'],
                        depot_return=truck['return_complete'],clean_ready=ready)
        lines.append(line)
    return lines


def control(job,record,p):
    key = job['key']
    r=record['result']
    info=r['info']
    require(record['job']==job and p.model_number==job['model'] and
            info.get('seed',SEED)==SEED and job['seconds']==SECONDS, key)
    base = dict(key=key,case=job['case'],hub=job['case'][:3],scenario=job['scenario'],policy=job['policy'],
                orders=len(p.orders),boxes=p.total,seed=SEED,wall=record['wall'],raw_status=info['status'],
                profile=p.cost_profile.hash,e1_rate=job['e1_rate'],e2_rate=job['e2_rate'],reason='')
    if info.get('objective') is None:
        require(info['status'] in ('HEURISTIC_NO_SOLUTION','NO_SOLUTION','NO_SOLUTION_FOUND','INFEASIBLE',
                                   'TIME_LIMIT'),(key,info['status']))
        return dict(base,status='INFEASIBLE' if info.get('proven_infeasible') else 'NO_SOLUTION_FOUND',
                    objective=None,reason=info['status'],final_replay=0)
    require(r['objective_mode']=='cost' and info['status'] in ('OPTIMAL','FEASIBLE'),(key,info['status']))
    a=replay(p,r)
    distances=a['distances']
    transport=job['e1_rate']*distances['e1']+job['e2_rate']*distances['e2']
    pool=r['container_pool_size'] if p.reusable else 0
    packaging=.28*pool+.1*p.total if p.reusable else 3.1*p.total
    require(isclose(transport+packaging,info['objective'],abs_tol=EPS)
            and distances['e1']>0 and distances['e2']>0,key)
    mapping=r.get('assignment',input_assignment(p))
    return dict(base,status='FEASIBLE',objective=info['objective'],final_replay=1,
                transport=transport,packaging=packaging,e1_km=distances['e1'],e2_km=distances['e2'],
                pool=pool,e1_trips=len(r['e1_trips']),e2_trips=len(r['e2_trips']),candidates=len(p.satellites),
                active_sites=len(set(mapping.values())),changed_nearest=sum(mapping[o.customer]!=o.satellite
                for o in p.orders),assignment='|'.join(mapping[o.customer] for o in p.orders))

BLOCKS = tuple(section+str(n) for section in ('base','paired') for n in (7,20,50))


def block(job):
    return ('base' if job['scenario']=='strict' else 'paired')+str(job['orders'])


def audit(folder, jobs, wait_until):
    groups=defaultdict(list)
    for job in jobs:
        groups[job['case'],job['scenario']].append(job)
    sources, runs, controls, transport, chains = {}, [], [], [], []

    def checked(path):
        while not path.exists() and monotonic()<wait_until:
            sleep(2)
        sources[path.relative_to(folder).as_posix()]=sha(path)
        return path

    for (case, level), tasks in groups.items():
        j=next(item for item in tasks if item['model']==6)
        p=instance(j)
        matrices(p,rows(DATA/j['file']))
        path=checked(caps.first_path(folder,j))
        first,code=check_first(folder,j,p)
        require(code==sha(path) and first['wall']>0,case)
        step=first['result']
        first_key='transport_'+level+'_'+case
        if step['feasible']:
            chains.extend(trace(p.with_options(free_assignment=True),step,first_key))
        transport.append(dict(key=first_key,case=case,scenario=level,wall=first['wall'],
                              status=step['info']['status'],sha256=code,seed=SEED,
                              assignment='|'.join(step['assignment'][o.customer] for o in p.orders)
                              if step['feasible'] else ''))
        for job in tasks:
            name=job['key']
            path=checked(folder/'routes'/(name+'.json'))
            record=read(path)
            require(record['job']==job and 'error' not in record,(name,record.get('error')))
            r=record['result']
            if job['model']!=6:
                actual=instance(job)
                row=control(job,record,actual)
                controls.append(row)
            else:
                require(job['profile']==p.cost_profile.hash and job['seed']==SEED and
                        job['cap']==(p.total*job['labels'][0]+99)//100,name)
                row=check_job(folder,job,p,(first,code),profile=job['profile'],e1_rate=job['e1_rate'])
                row.update(profile=job['profile'],e1_rate=job['e1_rate'],e2_rate=job['e2_rate'],
                           wash_min=job['wash_min'],assignment='',model=6)
                actual=p.with_options(free_assignment=job['policy']=='joint',pool_max=job['cap'])
                if job['policy']=='sequential' and step['feasible']:
                    actual=actual.assigned(step['assignment'])
                if row['final_replay']:
                    require(row['e1_km']>0 and row['e2_km']>0 and not row['colocated_trips']
                            and r['info']['free_assignment']==(job['policy']=='joint'),name)
                    row['assignment']='|'.join(r['assignment'][o.customer] for o in p.orders)
                runs.append(row)
            if row['final_replay']:
                chains.extend(trace(actual,r,name))
    report=dict(tasks=len(jobs),m6=Counter(r['status'] for r in runs),other=Counter(r['status'] for r in controls),
                first=Counter(r['status'] for r in transport),order_routes=len(chains),
                forward_units=sum(x['units'] for x in chains),
                reverse_units=sum(x['units'] for x in chains if x['clean_ready'] is not None),
                complete_reverse=sum(x['clean_ready'] is not None for x in chains),
                final_replays=sum(r['final_replay'] for r in runs+controls),
                free_replays=sum(r['final_replay'] for r in runs if r['policy']!='joint'),
                missing=Counter(r['reason'] for r in runs+controls if r['reason']))
    require(len(sources)==len(jobs)+len(transport) and len(runs+controls)==len(jobs), 'Missing job')
    return {'checks.json':json_bytes(report),'runs.csv':csv(runs),'controls.csv':csv(controls),
            'transport.csv':csv(transport),'chains.csv':csv(chains),'sources.json':json_bytes(sources)}


def verify(folder,check=False,wait_seconds=0,smoke=False):
    spec=read(folder/'plan.json')
    require(plan(folder,spec['workers'])==spec,'Changed plan, input or solver')
    deadline=monotonic()+wait_seconds
    total = {}
    for name in (('smoke',) if smoke else BLOCKS):
        jobs=[j for j in spec['tasks'] if (j['case']=='CS1_007_R01' and j['scenario']=='strict'
                                          if smoke else block(j)==name)]
        files=audit(folder,jobs,deadline)
        dest=folder/'audit'/name
        output_files(dest,files,check or dest.exists())
        print(name,files['checks.json'].decode(),flush=True)
        total[name]={k:sha(dest/k) for k in files}
    if not smoke:
        data=dict(plan_sha256=sha(folder/'plan.json'),blocks=total)
        path=folder/'audit/index'
        output_files(path,{'hashes.json':json_bytes(data)},check or path.exists())


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--smoke',action='store_true')
    parser.add_argument('--wait-seconds',type=int,default=0)
    args=parser.parse_args()
    verify(args.folder,args.check,args.wait_seconds,args.smoke)
