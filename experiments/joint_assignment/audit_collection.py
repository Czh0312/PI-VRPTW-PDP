"""Independently replay both pickup policies and measure stock held for later trucks."""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path

from models.common.no_batch.audit import audit_solution
from tools.data.build_jakarta_v2 import json_bytes, rows
from .audit_acceptance import csv, matrices, output_files, replay
from .common import EPS
from .compare_collection import ARCHIVE, ARMS, instance, plan, read, require, route, sha, source
from .phase8_cap_analysis import partitions, summary
from .report_dispatch import deltas
from .strict_experiment import DATA


def pickup_stock(chains):
    """Count arrivals before starts at each tick. Simultaneous trucks share one stock."""
    arrivals, loads = defaultdict(Counter), defaultdict(list)
    for e in chains:
        site = e['site']
        arrivals[site][e['site_return']] += e['units']
        loads[site,e['truck_pickup']].append(e)
    taken = Counter()
    for (site,tick), orders in sorted(loads.items()):
        available = sum(n for t,n in arrivals[site].items() if t<=tick)-taken[site]
        boxes = sum(o['units'] for o in orders)
        trips = {o['truck_back'] for o in orders}
        require(0 < boxes <= available, (site,tick))
        taken[site] += boxes
        yield dict(site=site,tick=tick,trucks=len(trips),available=available,
                   collected=boxes,left=available-boxes,split=int(boxes<available or len(trips)>1))
    require(all(taken[s]==sum(a.values()) for s,a in arrivals.items()), 'Outstanding stock')


def full_on_same_stops(problem, r, events):
    """Diagnostic only. Move ready orders forward, keeping every truck, stop and tick."""
    candidate = deepcopy(r)
    stops = [e for t in candidate['e1_trips'] for e in t['events'] if e['kind']=='p']
    if len({(s['start'],s['site_id']) for s in stops}) != len(stops):
        return 'simultaneous', None
    pending = {e['order']:e for e in events}
    for stop in sorted(stops,key=lambda e:e['start']):
        ids = [i for i,e in pending.items() if e['site']==stop['site_id'] and e['site_return']<=stop['start']]
        if not ids:
            return 'empty_stop', None
        stop.update(order_ids=ids,quantity=sum(pending.pop(i)['units'] for i in ids))
    require(not pending, 'Uncollected order')
    checked = audit_solution(problem,candidate)
    if checked['valid']:
        return 'feasible', checked['objective']
    return '|'.join(sorted({e['code'] for e in checked['errors']})), None


def audit_arm(root, arm, j, p, config):
    key = j['key']
    partial = arm=='partial'
    rec = read(route(root,arm,j))
    r = rec['result']
    require(rec['arm']==arm and r['info']['partial_collection'] is partial, key)
    q = p.with_options(partial_collection=partial)
    row, events, _, _ = replay(rec,j,1,q,None,None,config)
    stock = list(pickup_stock(events))
    splits = sum(x['split'] for x in stock)
    require(partial or not splits, key)
    row.update(arm=arm,split_visits=splits,uses_partial=int(splits>0),chains=len(events),
               same_stops_full='',same_stops_cost=None)
    if r['feasible']:
        # A full collection must remain valid. A partial one can violate
        # only the old requirement to remove all available orders at once.
        other = q.with_options(free_assignment=True,pool_max=j['cap'],partial_collection=not partial)
        check = audit_solution(other,r)
        require(check['valid']==(not splits) and
                all(e['code']=='E1_INCOMPLETE_COLLECTION' for e in check['errors']), key)
        if splits:
            row['same_stops_full'],row['same_stops_cost'] = full_on_same_stops(other,r,events)
        cost = r['cost_components']
        require(abs(cost['cleaning']-.10*j['boxes'])<EPS and abs(cost['container_pool']-.28*row['pool'])<EPS
                and abs(row['objective']-row['transport']-cost['cleaning']-cost['container_pool'])<EPS,key)
        row.update(cleaning=cost['cleaning'],pool_cost=cost['container_pool'])
    return row, [dict(arm=arm,key=key,**s) for s in stock]


def reference():
    # Read old results only at audit time. No archived route is offered to search.
    hashes = read(ARCHIVE/'evidence/files.json')
    for f in ('audit/runs.csv','results/outcomes.csv'):
        require(sha(ARCHIVE/f)==hashes[f],f)
    baseline = {r['key']:r for r in rows(ARCHIVE/'audit/runs.csv') if r['repeat']=='1'}
    outcomes = {r['joint_key']:r for r in rows(ARCHIVE/'results/outcomes.csv') if r['control']=='sequential'}
    require(len(outcomes)==1260 and sum(int(r['historical_23']) for r in outcomes.values())==23,'V5 panel')
    return baseline, outcomes


def pair(j, a, b, archived, old):
    key = j['key']
    seq = archived[key.removesuffix('_joint')+'_sequential']
    return dict(key=key,scenario=j['scenario'],orders=j['orders'],case=j['case'],boxes=j['boxes'],
                cap=j['cap'],pct=j['labels'][0],**deltas(a,b),uses_partial=b['uses_partial'],
                split_visits=b['split_visits'],same_stops_full=b['same_stops_full'],
                same_stops_cost=b['same_stops_cost'],same_start=int(a['initial_id']==b['initial_id']),
                same_final=int(a['final_id']==b['final_id']),
                full_matches_v5=int(abs(float(archived[key]['objective'])-a['objective'])<EPS)
                if a['final_replay'] else 0, historical_23=int(old['historical_23']),
                previous_loss=int(old['persistent_loss']),sequential_v5=seq['objective'],
                against_sequential_v5=deltas(seq,b)['result'])


def stats(block):
    return dict(**summary(block), uses_partial=sum(r['uses_partial'] for r in block),
                split_visits=sum(r['split_visits'] for r in block),
                same_start=sum(r['same_start'] for r in block),same_final=sum(r['same_final'] for r in block),
                full_matches_v5=sum(r['full_matches_v5'] for r in block),
                losses_vs_old_sequential=sum(r['against_sequential_v5']=='loss' for r in block))


def verify(root):
    config = read(root/'plan.json')
    require(config==plan() and config['epsilon']==EPS, 'Input, source or plan changed')
    jobs = config['tasks']
    for arm in ARMS:
        paths = route(root,arm,jobs[0]).parent.glob('*.json')
        require({p.stem for p in paths}=={j['key'] for j in jobs}, arm)
    archived, outcomes = reference()
    runs, visits, pairs = [], [], []
    for tags,group in partitions(jobs,('scenario','case')):
        p = instance(group[0])
        matrices(p,rows(DATA/group[0]['file']))
        for j in group:
            for arm in ARMS:
                row, stock = audit_arm(root,arm,j,p,config)
                runs.append(row)
                visits.extend(stock)
            pairs.append(pair(j,*runs[-2:],archived,outcomes[j['key']]))
    groups = [dict(tags,**stats(block)) for fields in [('scenario',),('orders',),('pct',),
              ('scenario','orders'),('scenario','orders','pct')] for tags,block in partitions(pairs,fields)]
    checks = dict(overall=stats(pairs),historical_23=stats([r for r in pairs if r['historical_23']]),
                  uses_partial=stats([r for r in pairs if r['uses_partial']]),
                  same_stops_full=Counter(r['same_stops_full'] for r in pairs if r['uses_partial']),
                  previous_losses=stats([r for r in pairs if r['previous_loss']]))
    for tags,block in partitions(runs,('arm',)):
        checks[tags['arm']] = dict(initial=sum(r['initial_feasible'] for r in block),
            final=sum(r['final_replay'] for r in block),chains=sum(r['chains'] for r in block),
            over_6=sum(not r['on_time'] for r in block),cutoffs=sum(bool(r['cutoffs']) for r in block),
            seed_timeouts=sum(bool(r['seed_timeout']) for r in block),
            max_iterations=max(r['iterations'] for r in block),max_seconds=max(r['wall'] for r in block))
    return {'runs.csv':csv(runs),'pickups.csv':csv(visits),'pairs.csv':csv(pairs),
            'groups.csv':csv(groups),'checks.json':json_bytes(checks)}


def main(root,check):
    output_files(root/'audit',verify(root),check)
    files = {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
             if p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(root).parts}
    modules = {n:source(n) for n in ('audit_collection','audit_acceptance','audit_search','audit_dispatch',
               'audit_reuse','report_dispatch','verify_strict','verify_phase8_caps','verify_phase8_sensitivity',
               'phase8_cap_analysis')}
    output_files(root/'evidence',{'files.json':json_bytes(files),'modules.json':json_bytes(modules)},check)
    print(read(root/'audit/checks.json'))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    main(args.folder,args.check)
