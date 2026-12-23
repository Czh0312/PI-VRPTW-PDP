"""Verify original and like-for-like V5 pairs, both V6 runs and their own V5 prefixes."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import gap_panel, repeat_gap, run_gap
from .audit_acceptance import replay
from .audit_reuse import csv, ledger, output_files
from .common import EPS
from .diagnose_gap import excess, funnel, physical
from .gap_panel import ARCHIVE, PARTIAL, caps, problem, read, require, route, sha, source, threads
from .phase8_cap_analysis import partitions
from .stable_seed import identity
from .strict_experiment import DATA
from .strict_inputs import matrices
from .verify_strict import trace
from .verify_phase8_caps import check_first, check_solution

V6 = ('v6','repeat')
AUDITORS = ('audit_gap','diagnose_gap','audit_acceptance','audit_reuse','audit_search','audit_dispatch',
            'verify_strict','verify_phase8_caps','verify_phase8_sensitivity','phase8_cap_analysis')


def outcome(value):
    return 'loss' if value>EPS else 'win' if value < -EPS else 'tie'


def v5row(rec, j, p, first, cfg, arm):
    row,events,_,_ = replay(rec,j,1,p,*first,cfg)
    r = rec['result']
    require(row['final_replay'] and len(events)==50 and
            abs(r['cost_components']['cleaning']-.1*j['boxes'])<EPS,j['key'])
    return dict(row,arm=arm,**physical(p,r))


def v6rows(rec,j,p,cfg,arm):
    key = j['key']
    r = rec['result']
    info = r['info']
    base = rec['baseline']
    prefix = v5row(dict(base,job=j,repeat=1),j,p,(None,None),cfg,arm+'_prefix')
    q = p.with_options(free_assignment=True,pool_max=j['cap'])
    require(rec['job']==j and info['free_assignment'] and info['partial_collection'] and
            info['seed']==j['seed']==42 and rec['final_id']==identity(r,q) and
            0<base['wall']<=rec['wall'] and info['iterations']==prefix['iterations']+rec['counts']['evaluated']
            and info['iterations']<=cfg['iterations'],key)
    a = check_solution(q,r,key)
    require(a and len(trace(q,r,key))==j['orders'] and ledger(arm,j,r) and
            abs(r['cost_components']['cleaning']-.10*j['boxes'])<EPS,key)
    previous = prefix['objective']
    stages = rec['stages']
    require([x['stage'] for x in stages]==['v5','daily','layout','polish','exchange']
            and stages[0]['objective']==previous and stages[-1]['objective']==info['objective']
            and stages[-1]['assignment']==r['assignment'] and stages[-1]['evaluated']==rec['counts']['evaluated'],key)
    changes = {}
    elapsed = 0.
    used = 0
    for s in stages:
        require(s['objective']<=previous+EPS and elapsed<=s['elapsed']<=rec['wall'] and
                used<=s['evaluated'] and set(s['assignment'])==set(r['assignment']),key)
        changes[s['stage']+'_saving'] = previous-s['objective']
        previous,elapsed,used = s['objective'],s['elapsed'],s['evaluated']
    mapping = '|'.join(r['assignment'][o.customer] for o in p.orders)
    row = dict(key=key,arm=arm,case=j['case'],scenario=j['scenario'],pct=j['labels'][0],cap=j['cap'],
               orders=j['orders'],boxes=j['boxes'],final_replay=1,assignment=mapping,wall=rec['wall'],
               iterations=info['iterations'],first_iterations=0,on_time=int(rec['wall']<=j['seconds']),
               objective=a['objective'],pool=r['container_pool_size'],transport=a['transport_cost'],
               packaging=a['objective']-a['transport_cost'],e1_km=a['distances']['e1'],e2_km=a['distances']['e2'],
               final_id=rec['final_id'],cutoffs='|'.join(s['stage'] for s in stages if s['cutoff']),
               **physical(p,r),**changes)
    return prefix,row


def historical(root,rel,hashes):
    require(sha(root/rel)==hashes[rel],rel)
    return read(root/rel)


def inspect(args):
    root,old_hashes,partial_hashes,codes,labels,cfg,j,sj = args
    key = j['key']
    p = problem(j)
    matrices(p,rows(DATA/j['file']))
    old = p.with_options(partial_collection=False)
    free = p.with_options(pool_max=j['cap'],free_assignment=True)
    seq,ctrl = [read(route(root,x['policy'],x)) for x in (sj,j)]
    paid,code = check_first(root,sj,p)
    require(codes[caps.first_path(root,sj).stem]==code and paid['result']['info']['partial_collection']
            and all(v['result']['info']['partial_collection'] for v in (seq,ctrl)),key)
    if j['cap']==j['boxes']:
        require(len(trace(free,paid['result'],key))==j['orders'],key)
    oldfirst = check_first(ARCHIVE,sj,old)
    require(oldfirst[1]==old_hashes[caps.first_path(Path(),sj).as_posix()],key)
    hist = historical(ARCHIVE,'v5_1/routes/'+sj['key']+'.json',old_hashes)
    part = historical(PARTIAL,'partial/routes/'+key+'.json',partial_hashes)
    # Both sequential schedules must also be feasible in the current unrestricted M6.
    for data in (seq,hist):
        require(check_solution(free,data['result'],key),key)
    runs = {
        'old_seq':v5row(hist,sj,old,oldfirst,cfg,'old_seq'),
        'old_joint':v5row(part,j,p,(None,None),cfg,'old_joint'),
        'sequential':v5row(seq,sj,p,(paid,code),cfg,'sequential'),
        'joint':v5row(ctrl,j,p,(None,None),cfg,'joint'),
    }
    focus = int(key in cfg['cohort'])
    tags = dict(key=key,case=j['case'],scenario=j['scenario'],cap=j['cap'],pct=j['labels'][0],focus=focus)
    prior = labels[key]
    require(abs(float(prior['right_cost'])-runs['old_joint']['objective'])<EPS
            and abs(float(prior['sequential_v5'])-runs['old_seq']['objective'])<EPS
            and focus==int(prior['previous_loss']=='1' and
                           runs['old_joint']['objective']>runs['old_seq']['objective']+EPS),key)
    def assignment(rec):
        return rec['result']['assignment']
    recs = {arm:read(route(root,arm,j)) for arm in V6}
    for arm,rec in recs.items():
        runs[arm+'_prefix'],runs[arm] = v6rows(rec,j,p,cfg,arm)
    # The archived constructor affected cold starts only. Verify replay of the
    # assignment-stage IDs instead of assuming the old stage was identical.
    targets = dict(historical=assignment(hist),matched=assignment(seq),v6=assignment(recs['v6']))
    gates = funnel(free,ctrl,targets)
    def screening(rec):
        dispatch = rec['result']['info']['dispatch']
        stage = {k:v for k,v in dispatch['stages'][0].items() if k!='seconds'}
        return (rec['construction']['seed_id'],stage,dispatch.get('assignment_feasible',0),
                dispatch['finalists'],assignment(rec))
    if focus and screening(part)!=screening(ctrl):
        gates['historical'] = funnel(free,part,{'historical':targets['historical']})['historical']
    comparisons = []
    for label,left,right in [('historical','old_seq','old_joint'),('matched','sequential','joint'),
                             ('v6','sequential','v6'),('repeat','sequential','repeat')]:
        x,y = runs[left],runs[right]
        delta = excess(j,x,y)
        line = dict(tags,comparison=label,control=x['objective'],joint=y['objective'],
                    result=outcome(delta['objective_delta']),**delta)
        if label in ('historical','matched'):
            for name in ('initial_cost','after_assignment','before','pre_truck'):
                line[name+'_gap'] = y[name]-x[name] if x[name] is not None and y[name] is not None else None
            if label=='matched' or focus:
                line.update(gates[label])
        comparisons.append(line)
    rates = {r['comparison']:r for r in comparisons}
    detail = dict(tags,old_gap=rates['historical']['objective_delta'],
                  freight_changed=sum(u!=assignment(paid)[k] for k,u in assignment(oldfirst[0]).items()),
                  seq_change=runs['sequential']['objective']-runs['old_seq']['objective'],
                  joint_change=runs['joint']['objective']-runs['old_joint']['objective'],
                  seq=runs['sequential']['objective'],v5=runs['joint']['objective'],
                  old_gate=rates['historical'].get('gate',''),matched_gate=gates['matched']['gate'],
                  new_map_gate=gates['v6']['gate'],v5_result=rates['matched']['result'],
                  v5_gap=rates['matched']['objective_delta'],v5_e1=rates['matched']['e1'],
                  v5_e2=rates['matched']['e2'],v5_pool=rates['matched']['pool_cost'],
                  v5_changed=rates['matched']['changed_orders'],v5_primary=rates['matched']['largest_extra'])
    for arm in V6:
        r,prefix = runs[arm],runs[arm+'_prefix']
        detail.update({arm:r['objective'],arm+'_result':rates[arm]['result'],
                       arm+'_gap':rates[arm]['objective_delta'],arm+'_primary':rates[arm]['largest_extra'],
                       arm+'_prefix':prefix['objective'],arm+'_saving':prefix['objective']-r['objective'],
                       arm+'_wall':r['wall'],arm+'_cutoffs':r['cutoffs'],
                       arm+'_cross':recs[arm]['counts'].get('cross_site_accepted',0)})
        for name in ('daily','layout','polish','exchange'):
            detail[arm+'_'+name] = r[name+'_saving']
    detail.update(both_loss=int(all(rates[a]['result']=='loss' for a in V6)),
                  same_cost=int(abs(runs['v6']['objective']-runs['repeat']['objective'])<=EPS),
                  same_final=int(runs['v6']['final_id']==runs['repeat']['final_id']),
                  same_assignment=int(runs['v6']['assignment']==runs['repeat']['assignment']))
    return list(runs.values()),comparisons,detail


def cases(root,cfg):
    old = read(ARCHIVE/'evidence/files.json')
    part = read(PARTIAL/'evidence/files.json')
    labels = {r['key']:r for r in rows(PARTIAL/'audit/pairs.csv')}
    codes = read(root/'freight.json')
    jobs = { (j['scenario'],j['case'],j['cap'],j['policy']):j for j in cfg['tasks'] }
    joint = [j for j in jobs.values() if j['policy']=='joint']
    names = {caps.first_path(root,j).stem for j in joint}
    require(len(jobs)==560 and len(names)==70 and set(codes)==names==
            {p.stem for p in (root/'transport').glob('*.json')},'Freight panel')
    for arm in (*gap_panel.CONTROL,*V6):
        policy = 'sequential' if arm=='sequential' else 'joint'
        expected = {j['key'] for j in jobs.values() if j['policy']==policy}
        require(expected=={p.stem for p in (root/arm/'routes').glob('*.json')},arm)
    limits = {k:v for k,v in cfg.items() if k!='tasks'}
    for j in joint:
        key = j['key']
        sj = jobs[j['scenario'],j['case'],j['cap'],'sequential']
        rel = 'partial/routes/'+key+'.json'
        refs = ['v5_1/routes/'+sj['key']+'.json',caps.first_path(Path(),sj).as_posix()]
        yield root,{k:old[k] for k in refs},{rel:part[rel]},codes,{key:labels[key]},limits,j,sj


def groups(comparisons):
    for label,data in partitions(comparisons,('comparison',)):
        for scope,value in [('focus',1),('other',0),('all',None)]:
            panel = [r for r in data if value is None or r['focus']==value]
            cuts = [(),('scenario',),('pct',),('scenario','pct')]
            if label['comparison']=='matched' or (label['comparison']=='historical' and scope=='focus'):
                cuts.append(('gate',))
            for fields in cuts:
                for tags,block in partitions(panel,fields):
                    results = Counter(r['result'] for r in block)
                    nums = ('control','joint','objective_delta','e1','e2','pool_cost','radial_cost',
                            'van_route_cost','pool_delta','paired_delta','d_stops_delta','p_stops_delta')
                    totals = {n:sum(r[n] for r in block) for n in nums}
                    yield dict(label,scope=scope,**tags,n=len(block),win=results['win'],tie=results['tie'],
                               loss=results['loss'],gap_pct=100*totals['objective_delta']/totals['control'],
                               loss_cost=sum(r['objective_delta'] for r in block if r['result']=='loss'),
                               same_map=sum(r['changed_orders']==0 for r in block),**totals)


def summary(runs,details):
    def timing(data):
        seconds = [r['wall'] for r in data]
        return dict(n=len(data),valid=sum(r['final_replay'] for r in data),
                    late=sum(1-r['on_time'] for r in data),mean=sum(seconds)/len(data),maximum=max(seconds),
                    max_iterations=max(r['first_iterations']+r['iterations'] for r in data),
                    cutoffs=dict(Counter(r['cutoffs'] for r in data if r['cutoffs'])))
    result = {k['arm']:timing(block) for k,block in partitions(runs,('arm',))}
    for arm in ('old_seq','sequential'):
        times = [r['charge'] for r in runs if r['arm']==arm and r['pct']==100]
        result[arm]['freight'] = dict(n=len(times),over_three=sum(t>3 for t in times),
                                      maximum=max(times),minimum=min(times),mean=sum(times)/len(times))
    matched = [r for r in details if r['pct']==100]
    checks = dict(timing=result,freight_changed=sum(bool(r['freight_changed']) for r in matched))
    for scope in ('focus','all'):
        panel = [r for r in details if scope=='all' or r['focus']]
        stats = dict(n=len(panel),**{n:sum(r[n] for r in panel) for n in
                                     ('same_cost','same_final','same_assignment','both_loss')})
        for arm in V6:
            gains = [r[arm+'_saving'] for r in panel]
            stats[arm] = dict(improved=sum(x>EPS for x in gains),regressed=sum(x < -EPS for x in gains),
                              saved=sum(gains),**{k:sum(r[arm+'_'+k] for r in panel) for k in
                                                ('daily','layout','polish','exchange')})
        checks[scope] = stats
    return checks


def verify(root):
    cfg = gap_panel.plan()
    require(cfg==read(root/'plan.json') and run_gap.experiment(root)==read(root/'v6/plan.json') and
            repeat_gap.plan(root)==read(root/'repeat/plan.json'),'Release or code changed')
    threads()
    runs,comparisons,details = [],[],[]
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        for i,(a,b,c) in enumerate(pool.map(inspect,cases(root,cfg)),1):
            runs.extend(a)
            comparisons.extend(b)
            details.append(c)
            if i%70==0:
                print(i,'paired cases replayed',flush=True)
    focus = sorted((r for r in details if r['focus']),key=lambda r:-r['old_gap'])
    require(len(details)==280 and len(focus)==180 and len(comparisons)==1120 and len(runs)==2240,'Missing results')
    persistent = sorted((r for r in details if r['both_loss']),key=lambda r:-r['v6_gap'])
    checks = summary(runs,details)
    return {'runs.csv':csv(runs),'comparisons.csv':csv(comparisons),'groups.csv':csv(list(groups(comparisons))),
            'details.csv':csv(details),'focus180.csv':csv(focus),'persistent.csv':csv(persistent),
            'checks.json':json_bytes(checks)}


def report(root,check):
    output_files(root/'audit',verify(root),check)
    files = {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
             if p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(root).parts}
    sources = {n:source(n) for n in AUDITORS}
    output_files(root/'evidence',{'files.json':json_bytes(files),'modules.json':json_bytes(sources)},check)
    print(len(files),'files checked' if check else 'files indexed',flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    report(args.folder,args.check)
