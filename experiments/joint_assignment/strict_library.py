"""Common timetable diagnostics and frozen historical trips, outside the ranking."""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import fmean

from models.common.no_batch.audit import audit_solution
from tools.data.build_jakarta_v2 import rows, json_bytes
from .common import EPS
from .phase8_cap_analysis import aggregate, compared, groups, partitions
from .phase8_sensitivity import BASE, PAIRS, load
from .phase8_sensitivity_replay import catalog
from .strict_analysis import OLD_RUNS, read_blocks
from .strict_experiment import DATA, read, require, sha
from .verify_phase6 import physical_plan, reprice
from .verify_strict import BLOCKS, csv, output_files


def distances(p, r):
    def length(points):
        return sum(p.distance(a,b) for a,b in zip(points,points[1:]))
    one, two = 0., 0.
    for t in r['e1_trips']:
        one += length([p.depot, *(e['site_id'] for e in t['events']), p.depot])
    for t in r['e2_trips']:
        s = t['satellite_id']
        two += length([s, *(p.order_map[e['order_id']].customer for e in t['events']), s])
    return one,two


def relocate_fixed_trips(p, r, record):
    # The geography-only difference can be evaluated even when a trip misses its clock.
    a,b = distances(p,r)
    x,y = a-float(record['e1_km']),b-float(record['e2_km'])
    replay = audit_solution(p.with_options(pool_max=int(record['cap'])),r,repeat=True)
    valid = replay['valid'] and replay['periodic_replay']['valid']
    reasons = '|'.join(sorted({e['code'] for e in replay['errors']}))
    return dict(key=record['key'],case=record['case'],hub=record['hub'],orders=record['orders'],
                policy=record['policy'],pct=record['pct'],delta_e1_km=x,delta_e2_km=y,
                delta_fee=x*p.distance_cost['e1']+y*p.distance_cost['e2'],
                same_clock_valid=valid,reasons=reasons)


def frozen_summary(records):
    for tags, block in partitions(records, ('policy','pct')):
        for field,value,batch in groups(block):
            yield dict(**tags,group=field,value=value,n=len(batch),
                       same_clock_valid=sum(r['same_clock_valid'] for r in batch),
                       **{k:fmean(r[k] for r in batch) for k in ('delta_fee','delta_e1_km','delta_e2_km')})


def locked_frontier(items, cap, mapping):
    usable = [r for r in items if r['pool']<=cap]
    def best(seq):
        return min(seq,key=lambda r:r['cost'],default={})
    a = best(r for r in usable if r['mapping']==mapping)
    b = best(usable)
    return dict(left_source=a.get('source'),right_source=b.get('source'),size=len(items),
                admissible=len(usable), **compared(dict(objective=a.get('cost')),dict(objective=b.get('cost'))))


def library(folder, blocks):
    require(sha(BASE/'results/runs.csv')==OLD_RUNS, 'Old run index')
    current = read_blocks(folder,'audit','runs.csv',blocks)
    info = {r['case']:r for r in rows(DATA/'case_index.csv') if r['scenario']=='strict'}
    hashes = {k:v for b in blocks for k,v in read(folder/'audit'/b/'sources.json').items()}
    original = [r for r in rows(BASE/'results/runs.csv') if r['scenario']=='base' and 'base'+r['orders'] in blocks]
    records, frozen = [], []
    for history, panel, codes, root in [(False,current,hashes,folder),
                                         (True,original,read(BASE/'audit/sources.json'),BASE)]:
        for tags, block in partitions(panel,('case','hub','orders','scenario')):
            case = tags['case']
            require(len(block)==12, tags)
            case_info = info[case]
            q = load(DATA/case_info['file']).with_options(free_assignment=True)
            p = load(PAIRS/'base'/case_info['source']).with_options(free_assignment=True) if history else q
            schedules = {}

            def add(name):
                require(sha(root/name)==codes[name],name)
                r = read(root/name)['result']
                if not r or not r['feasible']:
                    return None, None
                route = physical_plan(r)
                key = json.dumps(route, sort_keys=True)
                if key not in schedules:
                    fresh = reprice(p,route)
                    require(fresh is not None, name)
                    schedules[key] = dict(fresh,source=name)
                return schedules[key],route

            prior,_ = add('transport/'+tags['scenario']+'_'+case+'.json')
            for row in block:
                obj,plan = add('routes/'+row['key']+'.json')
                require(bool(obj)==(row['status']=='FEASIBLE'),row['key'])
                if obj:
                    require(obj['pool']==int(row['pool']) and
                            abs(obj['cost']-float(row['objective']))<EPS,row['key'])
                    if history:
                        km1,km2 = distances(p,plan)
                        require(abs(km1-obj['km1'])<EPS and abs(km2-obj['km2'])<EPS,row['key'])
                        frozen.append(relocate_fixed_trips(q,plan,row))
            items = list(schedules.values())
            for level, batch in partitions(block,('pct','cap')):
                cap = int(level['cap'])
                require(len(batch)==3, tags)
                for mode, score in [('paid_assignment',locked_frontier(items,cap,
                                      prior['mapping'] if prior else None)),
                                    ('library_freight',catalog(p,cap,items))]:
                    require(score['result']!='loss',tags)
                    records.append(dict(**tags,**level,method=mode,**score))
    return records, frozen


def run(folder,check=False,preview=False):
    blocks = tuple(b for b in BLOCKS[:3] if not preview or (folder/'audit'/b/'sources.json').exists())
    scores, frozen = library(folder,blocks)
    stats = dict(contrasts=len(scores), frozen=len(frozen),
                 valid=sum(r['same_clock_valid'] for r in frozen), results=Counter(r['result'] for r in scores))
    print(stats,flush=True)
    if not preview:
        require(len(scores)==1680 and len(frozen)==1260,stats)
        output_files(folder/'library',{'pairs.csv':csv(scores),
              'summary.csv':csv(list(aggregate(scores, ('scenario','method','pct')))),
              'frozen.csv':csv(frozen),'geometry.csv':csv(list(frozen_summary(frozen))),
              'checks.json':json_bytes(stats)},check)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--preview',action='store_true')
    args = parser.parse_args()
    run(args.folder,args.check,args.preview)
