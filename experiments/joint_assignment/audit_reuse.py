"""Dual-period independent custody replay and truck/stock ledgers, separate from solving."""
import argparse
from collections import Counter
from math import inf
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes
from .audit_dispatch import audit_block, csv, output_files, trace
from .common import EPS
from .compare_reuse import PREVIOUS, plan, instance, read, require, sha, solver
from .return_waves import from_result
from .wash_schedule import retime


def blocks(spec):
    for arm in spec['arms']:
        for n in (50,20,7):
            jobs = [j for j in spec['tasks'] if j['orders']==n and j['key'] in spec['arms'][arm]]
            if jobs:
                yield arm,'tight'+str(n),jobs


def ledger(arm,j,r):
    """Process every wash before any equal-time load. No transfer between trucks at a site."""
    if not r['feasible']:
        return []
    wash = j['wash_min']*60
    trips = sorted(r['e1_trips'],key=lambda t:(t['loading_start'],t['trip_id']))
    rows,stock = [],Counter()
    for t in trips:
        events = t['events']
        def boxes(kind):
            return sum(e['quantity'] for e in events if e['kind']==kind)
        loaded,back = boxes('d'),boxes('p')
        start,end = t['loading_start'],t['return_complete']
        stock[start] += loaded
        if back:
            stock[end+wash] -= back
        rows.append(dict(arm=arm,key=j['key'],case=j['case'],pct=j['labels'][0],policy=j['policy'],
                         vehicle=t['vehicle_id'],trip=t['trip_id'],load=start,departure=t['departure'],
                         outbound=loaded,empties=back,returned=end,clean_at=end+wash if back else None,
                         path='|'.join(e['site_id']+e['kind']+str(e['quantity']) for e in events)))
    used,peak = 0,0
    levels = {}
    for tick,delta in sorted(stock.items()):
        used += delta
        require(used>=0,j['key'])
        peak = max(peak,used)
        levels[tick] = used
    require(used==0 and peak==r['container_pool_size']<=j['cap'] and
            sum(x['empties'] for x in rows)==sum(x['outbound'] for x in rows)==j['boxes'],j['key'])
    for x in rows:
        t = x['load']
        future = [a['clean_at'] for a in rows if a['empties'] and a['returned']<=t<a['clean_at']]
        x.update(in_use_after_tick=levels[t],peak=peak,at_peak=int(x['outbound']>0 and levels[t]==peak),
                 wash_pending=sum(a['empties'] for a in rows if a['empties'] and a['returned']<=t<a['clean_at']),
                 next_clean_in=min(future)-t if future else None,
                 just_washed=sum(a['empties'] for a in rows if a['clean_at']==t))
    return rows


def vet(spec,arm,job,raw):
    key = job['key']
    info = raw['result']['info']
    stats = info['dispatch']
    require(raw['arm']==arm and raw['job']==job and info['seed']==spec['seed']==42 and
            raw['first_seconds']+raw['solver_seconds']+stats['reserved'] <= spec['seconds']+1e-6 and
            raw['solver_seconds']==stats['search_seconds'] and
            stats.get('evaluated',0)<=info['iterations']<=raw['iteration_limit'],key)
    if stats.get('before') is not None:
        require(abs(info['objective']-stats['after'])<EPS and stats['before']+EPS>=stats['after'],key)
    if arm=='v2' or job['orders']<32:
        require('pre_truck' not in stats,key)
        return
    require(stats['reserved']==solver.RESERVE and
            (arm=='v3' or stats.get('wave_plans',0)==0),key)
    if arm=='clock':
        require('projections' not in stats,key)
    if arm=='wait':
        require(all(not stats.get(k+'_attempts') for k in ('merge','shift','tail')),key)
    if stats['pre_truck'] is not None:
        require(stats['pre_truck']+EPS>=info['objective'],key)


def diagnosis(spec):
    """Re-time all 40 historical 50-order tours without exchanging solutions between arms."""
    files = read(PREVIOUS/'evidence/files.json')
    probes,clocks,witnesses = [],[],{}
    for j in spec['tasks']:
        if j['orders']!=50:
            continue
        key = j['key']
        rel = 'v2/routes/'+key+'.json'
        require(sha(PREVIOUS/rel)==files[rel],key)
        data = read(PREVIOUS/rel)
        require(j==data['job'],key)
        r = data['result']
        q = instance(j).with_options(pool_max=j['cap']).assigned(r['assignment'])
        clocks.extend(ledger('archive',j,r))
        value = retime(q,from_result(q,r),100,inf,Counter())
        require(value and value['pool']<=r['container_pool_size'],key)
        w = value['result']
        audit = w.pop('audit')
        require(audit['valid'] and audit['periodic_replay']['valid'] and
                audit['periodic_replay']['cycles']==2 and
                abs(audit['transport_cost']-r['info']['transport_cost'])<EPS,key)
        w['assignment'] = r['assignment']
        require(len(trace(q,w,key))==50,key)
        for layer in ('e1','e2'):
            def signature(schedule):
                return Counter((t['vehicle_id'],t.get('satellite_id'),
                       tuple((e['kind'],e.get('site_id'),tuple(e.get('order_ids',[e.get('order_id')])))
                             for e in t['events'])) for t in schedule[layer+'_trips'])
            require(signature(w)==signature(r),key)
        before,after = r['info']['objective'],value['objective']
        probes.append(dict(key=key,case=j['case'],policy=j['policy'],pct=j['labels'][0],
                           before=before,after=after,saved=before-after,original=r['container_pool_size'],
                           timed=value['pool'],reduction=r['container_pool_size']-value['pool']))
        clocks.extend(ledger('fixed_routes',j,w))
        witnesses[key] = w
    require(len(probes)==40,'Missing V2 clocks')
    return {'fixed_routes.csv':csv(probes),'trucks.csv':csv(clocks),'witnesses.json':json_bytes(witnesses)}


def verify(folder,check):
    spec = read(folder/'plan.json')
    require(spec==plan(),'Changed V3 plan')
    dest = folder/'diagnosis'
    output_files(dest,diagnosis(spec),check or dest.exists())
    index,summary = {},[]
    for arm,name,jobs in blocks(spec):
        root = folder/arm
        require(len(list((root/'routes').glob('*.json')))==len(spec['arms'][arm]),arm)
        files = audit_block(root,spec,arm,jobs,0)
        trucks = []
        for j in jobs:
            record = read(root/'routes'/(j['key']+'.json'))
            vet(spec,arm,j,record)
            trucks.extend(ledger(arm,j,record['result']))
        files['trucks.csv'] = csv(trucks)
        dest = root/'audit'/name
        output_files(dest,files,check or dest.exists())
        index[arm+'/'+name] = {f:sha(dest/f) for f in files}
        block = read(dest/'checks.json')
        summary.append(dict(panel=name,**block))
        print(arm,name,block['status'],flush=True)
    checks = {k:sum(b[k] for b in summary) for k in ('tasks','first','order_routes','units','replays')}
    checks.update(max_wall=max(b['max_wall'] for b in summary),unique_first=len(spec['first']))
    require(checks['tasks']==360 and checks['first']==45,'Incomplete comparison')
    files = {'index.json':json_bytes(index),'checks.json':json_bytes(checks)}
    dest = folder/'acceptance'
    output_files(dest,files,check or dest.exists())
    print(checks)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    verify(args.folder,args.check)
