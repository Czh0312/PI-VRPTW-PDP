"""Reconstruct all V8 checkpoints, paid assignment controls and six V7 queue probes."""
import argparse
from collections import Counter
from math import inf
from pathlib import Path
from statistics import mean

from tools.data.build_jakarta_v2 import json_bytes, rows
from .audit_gap import (AUDITORS, DATA, check_first, csv, excess, ledger, matrices,
                        outcome, output_files, v5row)
from .audit_routes import measure
from .common import EPS
from .gap_panel import caps, problem, read, require, route, sha, source
from .gap_search import Planner
from .run_vans import ARMS, BASE, V7, joint_key, plan
from .stable_seed import identity
from .van_queue import repack


def partners(result):
    pairs = {}
    for trip in result['e2_trips']:
        load = tuple(sorted(e['order_id'] for e in trip['events'] if e['kind']=='d'))
        for oid in load:
            pairs[oid] = load
    return pairs


def changes(left,right):
    a,b = partners(left),partners(right)
    require(a.keys()==b.keys(),'Changed order set')
    return sum(a[k]!=b[k] for k in a)


def check_run(rec,j,arm,p,paid=None,code=None):
    """Validate the charged clock and work record independently of the summary."""
    k,r = j['key'],rec['result']
    info,counts = r['info'],rec['counts']
    q = p.with_options(pool_max=j['cap'],free_assignment=True)
    charge = used = 0
    if paid:
        q = q.assigned(paid['result']['assignment'])
        charge,used = paid['wall'],paid['result']['info']['iterations']
        require(r['assignment']==paid['result']['assignment'] and counts['maps']==1,k)
    require(rec['arm']==arm and rec['job']==j and (j['policy']=='sequential')==bool(paid)
            and info['partial_collection'] and info['free_assignment']==(not paid)
            and info['seed']==j['seed'] and r['solver_module']=='experiments.joint_assignment.van_dispatch'
            and rec['first_sha256']==code and rec['first_seconds']==charge and rec['first_iterations']==used
            and info['dispatch']==counts and rec['final_id']==identity(r,q)
            and counts['evaluated']==sum(counts.get(key,0) for key in ('projections','decodes','supply_checks','screened','local_trials'))
            and used+counts['evaluated']==info['iterations']==info['evaluations']<=100000
            and charge<info['runtime']<=rec['wall'],k)
    final = measure(q,r,j)
    history = info['incumbent_history']
    elapsed,cost = charge,inf
    for entry in history:
        require(entry['objective']<cost-EPS and elapsed<=entry['seconds']<=info['runtime'],k)
        elapsed,cost = entry['seconds'],entry['objective']
    require(abs(cost-final['objective'])<EPS and info['objective']==cost,k)
    stages = rec['stages']
    require([s['stage'] for s in stages]==['templates','queue','final'] and
            stages[-1]['changes']==len(history) and stages[-1]['evaluated']==counts['evaluated'],k)
    later = r
    for s in reversed(stages):
        snap = s['snapshot']
        if snap is not None:
            require(s['objective']<inf and s['objective']>measure(q,later,j,True)['objective']+EPS,k)
            later = snap
        value = measure(q,later,j,True) if later is not r else final
        require(abs(value['objective']-s['objective'])<EPS and
                (not paid or later['assignment']==paid['result']['assignment']),k)
    elapsed,work,n = charge,0,0
    for s in stages:
        i = s['changes']
        require(0<i<=len(history) and n<=i and history[i-1]['objective']==s['objective']
                and elapsed<=s['elapsed']<=info['runtime'] and history[i-1]['seconds']<=s['elapsed']
                and (i==len(history) or s['elapsed']<=history[i]['seconds'])
                and work<=s['evaluated']<=counts['evaluated'],k)
        elapsed,work,n = s['elapsed'],s['evaluated'],i
    log = dict(key=k,arm=arm,policy=j['policy'],scenario=j['scenario'],case=j['case'],pct=j['labels'][0],
               first_seconds=charge,wall=rec['wall'],late=int(rec['wall']>j['seconds']),cutoff=int(rec['cutoff']),
               first_iterations=used,iterations=info['iterations'],evaluated=counts['evaluated'],
               placements=counts.get('placements',0),queue_moves=counts.get('queue_moves',0),
               screened=counts.get('screened',0),decodes=counts.get('decodes',0),
               projections=counts.get('projections',0),local_trials=counts.get('local_trials',0),
               maps=counts['maps'],templates=counts.get('templates',0),final_id=rec['final_id'],
               **{s['stage']+'_cost':s['objective'] for s in stages},**final)
    return log,ledger(arm,j,r)


def historic(root,files,path):
    require(sha(path)==files[path.relative_to(root).as_posix()],path)
    return read(path)


def historical_lock(j,q,arm,files,prior):
    path = V7/'locked'/arm/(j['key']+'.json')
    rec = historic(V7,files,path)
    r = rec['prefix']['result']
    for s in rec['stages']:
        if s['snapshot']:
            r = dict(s['snapshot'],assignment=s['assignment'])
    fixed = measure(q,r,j,True)
    require(rec['job']==j and rec['arm']==arm and identity(r,q)==prior['locked_id'] and
            abs(fixed['objective']-float(prior['fixed']))<EPS,j['key'])
    return fixed


def probe(j,q,old,baseline):
    """Diagnostic only. No archived plan is passed to the timed optimizer."""
    planner = Planner(q)
    current = old
    fixed = q.assigned(old['assignment'])
    previous = measure(fixed,old,j,True)
    for stage,pair,relax in [('order',False,False),('pair',True,False),('wait',True,True)]:
        counts = Counter()
        proposal = repack(planner,fixed,current,inf,counts,100000,pair,12,relax)
        if proposal and proposal['objective']<previous['objective']-EPS:
            current = dict(proposal['result'],assignment=old['assignment'])
        after = measure(fixed,current,j,True)
        require(after['objective']<=previous['objective']+EPS and (pair or not changes(old,current)),j['key'])
        diff = excess(j,previous,after)
        yield dict(key=j['key'],stage=stage,before=previous['objective'],after=after['objective'],
                   gap=after['objective']-baseline,changed_partners=changes(old,current),
                   e1=diff['e1'],e2=diff['e2'],pool_cost=diff['pool_cost'],final_id=identity(current,q))
        previous = after


def compare(root,config,j,sj,releases):
    files,original,panel,prior,locks = releases
    k = j['key']
    p = problem(j)
    matrices(p,rows(DATA/j['file']))
    q = p.with_options(free_assignment=True,pool_max=j['cap'])
    paid,code = check_first(BASE,sj,p)
    require(code==original[caps.first_path(Path(),sj).as_posix()],k)
    control = historic(BASE,original,route(BASE,'sequential',sj))
    seq = v5row(control,sj,p,(paid,code),panel,'sequential')
    focus = k in config['focus']
    target = k in config['targets']
    tags = dict(key=k,scenario=j['scenario'],case=j['case'],pct=j['labels'][0],cap=j['cap'],
                target=int(target),focus=int(focus),risk=int(k in config['risk']))
    if focus:
        fixed = q.assigned(paid['result']['assignment'])
        ref = {a:historical_lock(sj,fixed,a,files,locks[k,a]) for a in ARMS}
        cheaper = min(ref.values(),key=lambda row:row['objective'])
    runs,events,probes,detail = [],[],[],[]
    records = {}
    for arm in ARMS:
        old = historic(V7,files,route(V7,arm,j))['result']
        old_row = measure(q,old,j)
        require(identity(old,q)==prior[k,arm]['final_id'] and
                abs(old_row['objective']-float(prior[k,arm]['final']))<EPS and
                abs(seq['objective']-float(prior[k,arm]['control']))<EPS,k)
        if target and arm=='forward':
            probes.extend(probe(j,q,old,cheaper['objective']))
        for job,stage,c in [(j,None,None),(sj,paid,code)]:
            rec = read(route(root,arm,job))
            records[arm,job['policy']] = rec
            row,log = check_run(rec,job,arm,p,stage,c)
            runs.append(row)
            events.extend(log)
        joint,locked = runs[-2:]
        j8,s8 = records[arm,'joint']['result'],records[arm,'sequential']['result']
        delta = excess(j,locked,joint)
        vs7 = excess(j,old_row,joint)
        x,y = joint['objective'],locked['objective']
        line = dict(tags,arm=arm,control=seq['objective'],v7=old_row['objective'],v8=x,locked=y,
                    gap=x-y,result=outcome(x-y),control_gap=x-seq['objective'],
                    vs_control=outcome(x-seq['objective']),vs_v7=outcome(x-old_row['objective']),
                    v7_gap=vs7['objective_delta'],v7_e1=vs7['e1'],v7_e2=vs7['e2'],v7_pool=vs7['pool_cost'],
                    v7_changed=vs7['changed_orders'],v7_new_partners=changes(old,j8),
                    v7_vans=old_row['vans'],v8_vans=joint['vans'],v8_pool=joint['pool'],fixed_pool=locked['pool'],
                    changed_orders=delta['changed_orders'],new_partners=changes(s8,j8),e1=delta['e1'],
                    e2=delta['e2'],pool_cost=delta['pool_cost'],joint_wall=joint['wall'],fixed_wall=locked['wall'],
                    late=joint['late']+locked['late'],cutoff=joint['cutoff']+locked['cutoff'])
        if focus:
            prev = locks[k,arm]
            old_gap = old_row['objective']-ref[arm]['objective']
            require(abs(old_gap-float(prev['gap']))<EPS and outcome(old_gap)==prev['result'],k)
            line.update(old_locked=ref[arm]['objective'],old_gap=old_gap,old_changed=int(prev['changed_orders']),
                        stronger=cheaper['objective'],stronger_gap=x-cheaper['objective'],
                        vs_stronger=outcome(x-cheaper['objective']))
        detail.append(line)
    pair = dict(tags)
    for name in ('joint','sequential'):
        a,b = (records[arm,name] for arm in ARMS)
        def work(r):
            return (r['counts'],[(s['changes'],s['objective'],s['evaluated']) for s in r['stages']])
        pair[name+'_same_final'] = int(a['final_id']==b['final_id'])
        pair[name+'_same_work'] = int(work(a)==work(b))
        pair[name+'_same_cost'] = int(abs(a['result']['info']['objective']-b['result']['info']['objective'])<EPS)
    pair.update(late=sum(t['late'] for t in detail),cutoff=sum(t['cutoff'] for t in detail),
                v7_stable=int(prior[k,'forward']['final_id']==prior[k,'reverse']['final_id']),
                both_loss=int(all(t['result']=='loss' for t in detail)),
                regression=int(any(t['vs_v7']=='loss' for t in detail)))
    for t in detail:
        for name in ('v8','locked','result','gap','vs_v7','vs_control','joint_wall','fixed_wall'):
            pair[t['arm']+'_'+name] = t[name]
    return runs,detail,pair,probes,events


def summarize(detail):
    for arm in ARMS:
        for label in ('target','focus','risk','strict','mixed',50,60,80,100,'all'):
            block = [t for t in detail if t['arm']==arm and
                     (label in ('all',t['scenario'],t['pct']) or t.get(label)==1)]
            for ref,field in [('locked','result'),('control','vs_control'),('v7','vs_v7'),
                              ('stronger','vs_stronger')]:
                if not all(field in t for t in block):
                    continue
                costs = sum(t[ref] for t in block)
                paid = sum(t['v8'] for t in block)
                scores = Counter(t[field] for t in block)
                yield dict(arm=arm,group=label,baseline=ref,n=len(block),win=scores['win'],
                           tie=scores['tie'],loss=scores['loss'],saving=costs-paid,
                           percent=100*(costs-paid)/costs,baseline_total=costs,joint_total=paid,
                           late=sum(t['late'] for t in block),cutoffs=sum(t['cutoff'] for t in block))


def check_batches(root,config,runs):
    """Audit admission times separately from chargeable solver work."""
    times = {(r['arm'],r['key']):r['wall']-r['first_seconds'] for r in runs}
    checked,expected = [],set()
    done = set()
    for group in (config['targets'],config['focus'],[joint_key(j) for j in config['tasks']]):
        block = set(group)-done
        done.update(block)
        jobs = [j['key'] for j in config['tasks'] if joint_key(j) in block]
        for arm in ARMS:
            sequence = jobs if arm=='forward' else jobs[::-1]
            step = config['batch']
            for offset in range(0,len(sequence),step):
                path = root/'batches'/f'{len(block)}_{arm}_{offset:03}.json'
                expected.add(path)
                log = read(path)
                keys = sequence[offset:offset+step]
                require(log['keys']==keys and set(log['resumed'])<=set(keys),path)
                peak = max((times[arm,k] for k in keys if k not in log['resumed']),default=0)
                require(log['elapsed']>=peak and log['idle']>=0 and
                        (offset+step>=len(sequence) or log['idle']>=config['pause']),path)
                checked.append(dict(group=len(block),arm=arm,offset=offset,n=len(keys),
                                    elapsed=log['elapsed'],idle=log['idle'],resumed=len(log['resumed'])))
    require(expected==set((root/'batches').glob('*.json')) and sum(t['n'] for t in checked)==len(times),
            'Missing batch logs')
    return checked


def verify(root):
    config = plan()
    require(read(root/'plan.json')==config,'Changed V8 plan')
    jobs = {j['key']:j for j in config['tasks']}
    for arm in ARMS:
        folder = root/arm/'routes'
        require({p.stem for p in folder.glob('*.json')}==set(jobs),folder)
    def index(name):
        return {(r['key'],r['arm']):r for r in rows(V7/'audit'/name)}
    releases = (read(V7/'evidence/files.json'),read(BASE/'evidence/files.json'),
                read(BASE/'plan.json'),index('runs.csv'),index('locked.csv'))
    runs,detail,pairs,probes,events = [],[],[],[],[]
    for j in config['tasks']:
        if j['policy']!='joint':
            continue
        sj = jobs[j['key'].removesuffix('joint')+'sequential']
        values = compare(root,config,j,sj,releases)
        r,d,p,t,e = values
        runs.extend(r)
        detail.extend(d)
        pairs.append(p)
        probes.extend(t)
        events.extend(e)
        if len(pairs)%70==0:
            print(len(pairs),'pairs verified',flush=True)
    focus = [t for t in detail if t['focus']]
    six = [t for t in focus if t['target']]
    require((len(runs),len(detail),len(pairs),len(focus),len(six),len(probes))==(1120,560,280,74,12,18),
            'Incomplete V8 run')
    batches = check_batches(root,config,runs)
    stats = {'batches':dict(n=len(batches),elapsed=sum(t['elapsed'] for t in batches),
                            idle=sum(t['idle'] for t in batches),resumed=sum(t['resumed'] for t in batches))}
    for name in ('target','focus','risk','all'):
        part = [p for p in pairs if name=='all' or p[name]]
        stats[name] = dict(n=len(part),**{key:sum(p[key] for p in part) for key in part[0]
                           if '_same_' in key or key in ('v7_stable','cutoff','late','both_loss','regression')})
    for name in ('joint','sequential'):
        block = [r for r in runs if r['policy']==name]
        stats[name] = dict(n=len(block),late=sum(r['late'] for r in block),cutoff=sum(r['cutoff'] for r in block),
                           max_wall=max(r['wall'] for r in block),mean_wall=mean(r['wall'] for r in block),
                           max_work=max(r['iterations'] for r in block))
    exceptions = [p for p in pairs if p['cutoff'] or p['late'] or p['regression'] or
                  any(p[a+'_result']=='loss' or p[a+'_vs_control']=='loss' for a in ARMS)
                  or any(not v for k,v in p.items() if '_same_' in k)]
    return {'runs.csv':csv(runs),'comparisons.csv':csv(detail),'pairs.csv':csv(pairs),
            'focus37.csv':csv(focus),'six.csv':csv(six),'probe.csv':csv(probes),'trucks.csv':csv(events),
            'groups.csv':csv(list(summarize(detail))),'stability.json':json_bytes(stats),
            'exceptions.csv':csv(exceptions),'batches.csv':csv(batches)}


def report(root,check):
    output_files(root/'audit',verify(root),check)
    files = {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
             if p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(root).parts}
    sources = {n:source(n) for n in (*AUDITORS,'audit_routes','audit_vans')}
    output_files(root/'evidence',{'files.json':json_bytes(files),'modules.json':json_bytes(sources)},check)
    print(len(files),'files checked' if check else 'files indexed',flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    report(args.root,args.check)
