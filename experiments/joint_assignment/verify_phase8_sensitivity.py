"""Check paid budgets, controls, operating clocks and two-period replay before comparisons."""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import monotonic, sleep

from models.common.cycle.assignment import input_assignment
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import json_bytes
from .common import EPS, K1, K2
from .phase8_cap_analysis import partitions
from .phase8_cap_bounds import limits
from .phase8_cap_prices import paper_floors
from .phase8_sensitivity import (ARCHIVE, BASE, PAIRS, PAPER, PAPER_LEVELS, PROFILE, RATIOS,
                                 SEED, WASHES, caps, instance, load, plan, require, sha)
from .verify_phase8_caps import check_first, check_job, output_files
from .verify_phase8_pilot import validate


def read(path):
    return json.loads(path.read_bytes())


def csv(data):
    return csv_bytes(data, list(dict.fromkeys(k for r in data for k in r)))


def problem(job):
    return load(PAIRS/job['file']) if job['scenario']=='base' else instance(job)


def route(folder, job):
    if job['scenario']=='base':
        folder = ARCHIVE if job['policy'] in PAPER else BASE
    return folder/'routes'/(job['key']+'.json')


def assignment(p, result):
    if not result or not result.get('feasible', True):
        return ''
    mapping = result.get('assignment') or input_assignment(p)
    return '|'.join(mapping[o.customer] for o in p.orders)


def check_paper(p, q, job, record, floor):
    key = job['key']
    require(p.cost_profile.hash == q.cost_profile.hash and p.total == q.total and
            p.satellites == q.satellites and vars(p.fleet) == vars(q.fleet) and
            p.operating_policy.cycle_start == q.operating_policy.cycle_start == 25200 and
            p.operating_policy.vehicle_deadline == q.operating_policy.cycle_end == 111600, key)

    def fields(obj):
        return [(o.id,o.customer,o.satellite,o.count,o.goods_weight,o.delivery_window,o.service_time,o.release_time)
                for o in obj.orders]
    require(fields(p)==fields(q) and all(p.distance(i,k)==q.distance(i,k) and
            p.network.travel_time(i,k)==q.network.travel_time(i,k) for i in p.network.nodes
            for k in p.network.nodes), key)
    row = validate(job,record,q,e1_rate=p.distance_cost['e1'])
    if row['status']=='FEASIBLE':
        require(record['result']['info']['seed']==SEED and row['transport']+EPS>=floor, key)
    return dict(row, key=key, profile=q.cost_profile.hash, transport_lb=floor,
                e1_rate=p.distance_cost['e1'], e2_rate=K2, archived=job['scenario']=='base')


def assess(folder, wait_seconds=0):
    spec = read(folder/'plan.json')
    require(plan(spec['workers'])==spec, 'Changed solver, inputs or control routes')
    deadline = monotonic()+wait_seconds
    sources = {}

    def await_file(path):
        while wait_seconds and not path.exists() and monotonic()<deadline:
            sleep(1)
        if path.is_relative_to(folder):
            tag, prefix = folder, 'new'
        elif path.is_relative_to(BASE):
            tag, prefix = BASE, 'caps_final'
        else:
            tag, prefix = ARCHIVE, 'paired/pilot'
        sources[prefix+'/'+path.relative_to(tag).as_posix()] = sha(path)
        return path

    tasks = spec['tasks']+spec['controls']+spec['paper_controls']
    records, paper, firsts = [], [], []
    batches = sorted(partitions(tasks, ('case','scenario')), key=lambda kv: (kv[1][0].get('orders',0),
                     kv[0]['case'], kv[0]['scenario']))
    for tags, batch in batches:
        level, case = tags['scenario'], tags['case']
        anchor = level=='base'
        job = next(j for j in batch if j['policy'] not in PAPER)
        root = BASE if anchor else folder
        p = problem(job)
        rate = K2*RATIOS[level] if level in RATIOS else K1
        profile = job.get('profile', PROFILE)
        require(p.distance_cost == {'e1':rate,'e2':K2} and p.cost_profile.hash==profile
                and p.operating_policy.cleaning_duration == 60*WASHES.get(level,15), case)
        path = await_file(caps.first_path(root, job))
        first, code = check_first(root, job, p)
        require(sha(path)==code, path)
        mapping = first['result'].get('assignment')
        firsts.append(dict(**tags, seed=SEED, wall=first['wall'], sha256=code,
                           status=first['result']['info']['status'], assignment=assignment(p, first['result'])))
        free = p.with_options(free_assignment=True, pool_max=p.total)
        curves = limits(free, mapping)
        floors = paper_floors(free) if level in PAPER_LEVELS else {}
        for j in batch:
            path = await_file(route(folder, j))
            method, key = j['policy'], j['key']
            require(j['seed']==SEED and j['seconds']==spec['seconds'] and j['file']==job['file'], key)
            if method in PAPER:
                q = load(PAIRS/j['file'], int(method[1])) if anchor else instance(j)
                row = check_paper(p, q, j, read(path), floors['fixed' if method=='M1' else 'joint'])
                paper.append(row)
                continue
            require(j['labels']==[j['labels'][0]] and j['cap']==(j['boxes']*j['labels'][0]+99)//100, key)
            row = check_job(root,j,p,(first,code),profile=profile,e1_rate=rate)
            require(row['status']!='ERROR', (key,row['reason']))
            lb, curve = curves.get(method, (None,{}))
            bound = min((v for n,v in curve.items() if n<=j['cap']),default=None)
            row.update(archived=anchor, profile=profile, wash_min=p.operating_policy.cleaning_duration//60,
                       e1_rate=rate, e2_rate=K2, ratio=rate/K2, pool_lb=lb, cost_lb=bound, gap_pct=None,
                       assignment='', colocated_orders=None, moved_site_orders=None)
            if row['status']=='FEASIBLE':
                r = read(path)['result']
                require(bound is not None and row['objective']+EPS>=bound and row['pool']>=lb, key)
                row['gap_pct'] = 100*max(0.,1-bound/row['objective'])
                row['assignment'] = assignment(p,r)
                row['colocated_orders'] = sum(p.distance(p.depot,r['assignment'][o.customer])==0 for o in p.orders)
                site = next(x['site'] for x in spec['relocations'] if x['case']==case)
                row['moved_site_orders'] = sum(r['assignment'][o.customer]==site for o in p.orders)
                if level=='relocate':
                    require(row['colocated_orders']==row['colocated_trips']==row['only_colocated']==0, key)
                if method=='sequential':
                    require(row['assignment']==firsts[-1]['assignment'], key)
            records.append(row)
        if len(firsts)%15==0:
            print('Checked',len(firsts),'case/settings',len(records),'M6',len(paper),'paper', flush=True)
    require(len(records)==990 and len(paper)==150 and len(firsts)==135 and len(sources)==1275,
            'Expected 180+810 M6, 30+120 paper and 135 transport records')
    require(len({r['key'] for r in records+paper})==1140 and all(r['status']!='ERROR' for r in paper),
            'Missing or erroneous output')
    report = dict(plan_sha256=sha(folder/'plan.json'), m6=Counter(r['status'] for r in records),
                  paper=Counter(r['status'] for r in paper), transport=Counter(r['status'] for r in firsts),
                  new_tasks=len(spec['tasks']), anchors=len(spec['controls'])+len(spec['paper_controls']),
                  free_replays=sum(r['final_replay'] for r in records if r['policy']!='joint'),
                  final_replays=sum(r['final_replay'] for r in records+paper),
                  reasons=Counter(r['reason'] for r in records+paper if r['reason']))
    return {'checks.json': json_bytes(report), 'runs.csv': csv(records), 'paper.csv': csv(paper),
            'transport.csv': csv(firsts), 'sites.csv': csv(spec['relocations']), 'sources.json': json_bytes(sources)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--wait-seconds',type=int,default=0)
    args = parser.parse_args()
    files = assess(args.folder, args.wait_seconds)
    output_files(args.folder/'audit',files,args.check)
    print(files['checks.json'].decode())
