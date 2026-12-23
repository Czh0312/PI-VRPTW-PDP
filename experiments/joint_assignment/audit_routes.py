"""Replay V7's E1-only and fixed-assignment stages before assessing joint results."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

from models.common.no_batch.audit import audit_solution
from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_full_load, probe_routes
from .audit_gap import (AUDITORS, DATA, check_first, check_solution, csv, ledger, matrices, outcome,
                        output_files, trace, v5row, v6rows)
from .common import EPS, WASH
from .diagnose_gap import excess, physical
from .gap_panel import caps, problem, read, require, route, sha, source
from .run_routes import ARMS, BASE, FULL, plan
from .stable_seed import identity

NAMES = ('truck','fixed','remap','polish')


def van_order(r):
    """Ignore retiming and the order of unrelated vehicles only."""
    fleet = defaultdict(list)
    for t in sorted(r['e2_trips'],key=lambda t:t['loading_start']):
        visits = tuple((e['order_id'],e['kind']) for e in t['events'])
        fleet[t['satellite_id'],t['vehicle_id']].append(visits)
    return fleet


def measure(q,r,j,snapshot=False):
    k = j['key']
    if snapshot:
        a = audit_solution(q,r)
    else:
        a = check_solution(q,r,k)
        require(a and abs(r['cost_components']['cleaning']-WASH*j['boxes'])<EPS,k)
    require(a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles']==2
            and a['minimum_pool_for_schedule']==r['container_pool_size']<=j['cap']
            and len(trace(q,r,k))==j['orders'],k)
    return dict(objective=a['objective'],pool=r['container_pool_size'],transport=a['transport_cost'],
                packaging=a['objective']-a['transport_cost'],e1_km=a['distances']['e1'],e2_km=a['distances']['e2'],
                assignment='|'.join(r['assignment'][o.customer] for o in q.orders),**physical(q,r))


def checkpoints(rec,j,p,cfg,arm,control,focus):
    k = j['key']
    prefix = rec['prefix']
    q = p.with_options(free_assignment=True,pool_max=j['cap'])
    if j['cap']==j['boxes']:
        audit_full_load.inspect(dict(prefix,job=j,arm=arm),p,j,cfg,arm,control)
    else:
        v6rows(dict(prefix,job=j),j,p,cfg,'v6')
    start = prefix['result']
    incumbent = start
    initial = last = measure(q,start,j)
    history = rec['history']
    final = rec['result']
    info = final['info']
    # Counter omits the key if the prefix exhausted the refinement window.
    # The iteration totals, checkpoints and retained solution must still agree.
    evaluated = rec['counts'].get('evaluated',0)
    require(evaluated>0 or (not history and rec['final_id']==prefix['final_id']),k)
    require(rec['job']==j and rec['arm']==arm and info['seed']==j['seed'] and
            info['partial_collection'] and info['free_assignment'] and
            info['iterations']==start['info']['iterations']+evaluated<=cfg['iterations']
            and info['evaluations']==start['info']['evaluations']+evaluated
            and rec['final_id']==identity(final,q) and [s['stage'] for s in rec['stages']]==list(NAMES),k)
    prior = initial['objective']
    elapsed = prefix['wall']
    for change in history:
        require(change['objective']<prior-EPS and elapsed<=change['seconds']<=rec['wall'],k)
        prior,elapsed = change['objective'],change['seconds']
    require(prior==info['objective'] and (history or rec['final_id']==prefix['final_id']),k)
    tags = dict(key=k,arm=arm,case=j['case'],scenario=j['scenario'],pct=j['labels'][0],cap=j['cap'])
    events = ledger(arm+'_v6',j,start)
    stages = []
    elapsed,used = prefix['wall'],0
    for s in rec['stages']:
        name = s['stage']
        snap = s['snapshot']
        require(elapsed<=s['elapsed']<=rec['wall'] and used<=s['evaluated']<=evaluated
                and s['objective']<=last['objective']+EPS and (snap is not None)==(
                    s['objective']<last['objective']-EPS and name!='polish'),k)
        if snap is not None:
            incumbent = dict(snap,assignment=s['assignment'])
        if name=='polish':
            incumbent = final
        if name in ('truck','fixed'):
            require(incumbent['assignment']==start['assignment'],(k,'Map changed before joint search'))
        if name=='truck':
            require(van_order(incumbent)==van_order(start),(k,'Van jobs changed in E1-only search'))
        actual = measure(q,incumbent,j,snapshot=True) if snap is not None else (
                 measure(q,final,j) if name=='polish' else last)
        require(s['assignment']==incumbent['assignment'] and abs(actual['objective']-s['objective'])<EPS
                and abs(actual['transport']-s['transport'])<EPS and all(actual[n]==s[n]
                    for n in ('trucks','vans','pool')),k)
        if name=='truck':
            require(abs(actual['e2_km']-initial['e2_km'])<EPS,k)
        if snap is not None or name=='polish':
            events.extend(ledger(arm+'_'+name,j,incumbent))
        delta = excess(j,control,actual)
        stages.append(dict(tags,stage=name,objective=actual['objective'],gap=delta['objective_delta'],
                           result=outcome(delta['objective_delta']),saving=last['objective']-actual['objective'],
                           trucks=actual['trucks'],vans=actual['vans'],pool=actual['pool'],e1=delta['e1'],
                           e2=delta['e2'],pool_cost=delta['pool_cost'],changed=delta['changed_orders'],
                           elapsed=s['elapsed'],evaluated=s['evaluated'],cutoff=int(s['cutoff'])))
        last,elapsed,used = actual,s['elapsed'],s['evaluated']
    require(used==evaluated and abs(sum(s['saving'] for s in stages)
            -(initial['objective']-last['objective']))<EPS,k)
    initial_gap = initial['objective']-control['objective']
    gap = excess(j,control,last)
    before = excess(j,initial,last)
    row = dict(tags,control=control['objective'],v6=initial['objective'],v6_gap=initial_gap,
               v6_result=outcome(initial_gap),v6_id=prefix['final_id'],v6_wall=prefix['wall'],
               v6_pool=initial['pool'],v6_trucks=initial['trucks'],v6_vans=initial['vans'],
               v6_e1=initial['e1_km'],v6_e2=initial['e2_km'],v6_same=int(initial['assignment']==control['assignment']),
               final=last['objective'],final_id=rec['final_id'],result=outcome(gap['objective_delta']),
               saving=-before['objective_delta'],saved_e1=-before['e1'],saved_e2=-before['e2'],
               saved_pool=-before['pool_cost'],final_pool=last['pool'],final_trucks=last['trucks'],
               final_vans=last['vans'],map_changes=before['changed_orders'],wall=rec['wall'],
               late=int(rec['wall']>j['seconds']),iterations=info['iterations'],
               cutoffs='|'.join(s['stage'] for s in stages if s['cutoff']),**gap)
    for s in stages:
        row[s['stage']+'_gap'] = s['gap']
        row[s['stage']+'_saving'] = s['saving']
    return row,stages,events if focus else []


def verified_inputs():
    original = read(BASE/'plan.json')
    labels = {r['key']:r for r in rows(FULL/'audit/combined.csv')}
    jobs = {j['key']:j for j in original['tasks']}
    files = {folder:read(folder/'evidence/files.json') for folder in (BASE,FULL)}
    return original,labels,jobs,files


def inspect(root,j,plan,inputs):
    cfg,labels,jobs,files = inputs
    k = j['key']
    label = labels[k]
    p = problem(j)
    matrices(p,rows(DATA/j['file']))
    sj = jobs[k.removesuffix('joint')+'sequential']
    paid,code = check_first(BASE,sj,p)
    path = route(BASE,'sequential',sj)
    require(files[BASE][str(path.relative_to(BASE))]==sha(path) and
            files[BASE][str(caps.first_path(BASE,sj).relative_to(BASE))]==code,k)
    ref = read(path)
    control = v5row(ref,sj,p,(paid,code),cfg,'sequential')
    q = p.with_options(pool_max=j['cap'],free_assignment=True)
    require(ref['result']['info']['partial_collection'] and check_solution(q,ref['result'],k)
            and abs(control['objective']-float(label['seq']))<EPS,k)
    tags = dict(key=k,case=j['case'],scenario=j['scenario'],pct=j['labels'][0],cap=j['cap'],
                focus=int(k in plan['focus']),half=int(k in plan['half']),same=int(k in plan['same']),
                original180=int(label['focus']))
    runs,stages = [],[]
    events = ledger('control',sj,ref['result']) if tags['focus'] else []
    for arm in ARMS:
        rec = read(route(root,arm,j))
        row,steps,trucks = checkpoints(rec,j,p,cfg,arm,control,tags['focus'])
        archive,method = (FULL,arm) if j['cap']==j['boxes'] else (BASE,'v6' if arm=='reverse' else 'repeat')
        old_path = route(archive,method,j)
        require(files[archive][old_path.relative_to(archive).as_posix()]==sha(old_path),k)
        old = read(old_path)
        old_gap = float(label[arm+'_gap'])
        require(abs(old['result']['info']['objective']-control['objective']-old_gap)<EPS,k)
        row.update(tags,historical_gap=old_gap,historical_result=outcome(old_gap),
                   baseline_same=int(old['final_id']==row['v6_id']),
                   vs_historical=outcome(row['objective_delta']-old_gap))
        runs.append(row)
        stages.extend(steps)
        events.extend(trucks)
    a,b = runs
    pair = dict(tags,control=a['control'],historical_gap=a['historical_gap'],
                same_cost=int(abs(a['final']-b['final'])<=EPS),same_final=int(a['final_id']==b['final_id']),
                same_prefix=int(a['v6_id']==b['v6_id']),both_loss=int(all(r['result']=='loss' for r in runs)))
    for r in runs:
        for name in ('result','v6_gap','truck_gap','fixed_gap','remap_gap','objective_delta','e1','e2','pool_cost',
                     'changed_orders','map_changes','v6_trucks','final_trucks','v6_pool','final_pool',
                     'wall','cutoffs','baseline_same','vs_historical','historical_gap'):
            pair[r['arm']+'_'+name] = r[name]
    return runs,stages,events,pair


def locked_comparison(root,cfg,inputs,runs):
    spec = probe_routes.plan(root)
    require(spec==read(root/'locked/plan.json'),'Locked probe changed')
    original,_,_,files = inputs
    controls = {(r['key'],r['arm']):r for r in runs}
    for arm in ARMS:
        folder = root/'locked'/arm
        require({p.stem for p in folder.glob('*.json')}=={j['key'] for j in spec['tasks']},folder)
        for j in spec['tasks']:
            k = j['key'].removesuffix('sequential')+'joint'
            rec = read(folder/(j['key']+'.json'))
            p = problem(j)
            first,code = check_first(BASE,j,p)
            require(code==files[BASE][caps.first_path(Path(),j).as_posix()] and
                    rec['job']==j and rec['arm']==arm and [s['stage'] for s in rec['stages']]==spec['stages'],k)
            prefix = rec['prefix']
            old = v5row(prefix,j,p,(first,code),original,'locked')
            start = incumbent = prefix['result']
            q = p.with_options(pool_max=j['cap']).assigned(first['result']['assignment'])
            previous,elapsed,used = old['objective'],old['wall'],0
            for st in rec['stages']:
                snap = st['snapshot']
                require(st['assignment']==start['assignment'] and elapsed<=st['elapsed'] and
                        used<=st['evaluated'] and st['objective']<=previous+EPS and
                        (snap is not None)==(st['objective']<previous-EPS),k)
                if snap is not None:
                    incumbent = dict(snap,assignment=st['assignment'])
                if st['stage']=='truck':
                    require(van_order(incumbent)==van_order(start),k)
                actual = measure(q,incumbent,j,snapshot=True)
                require(abs(actual['objective']-st['objective'])<EPS and ledger('locked',j,incumbent),k)
                previous,elapsed,used = actual['objective'],st['elapsed'],st['evaluated']
            require(rec['wall']==elapsed and rec['iterations']==used+old['first_iterations']+
                    old['iterations']<=cfg['iterations'],k)
            joint = controls[k,arm]
            joint_plan = read(route(root,arm,{'key':k}))['result']
            parts = excess(j,actual,measure(p.with_options(pool_max=j['cap'],free_assignment=True),
                                          joint_plan,j))
            require(abs(parts['objective_delta']-(joint['final']-previous))<EPS,k)
            yield dict(key=k,arm=arm,case=j['case'],scenario=j['scenario'],pct=j['labels'][0],
                       half=joint['half'],same=joint['same'],reference=joint['control'],
                       before=old['objective'],truck=rec['stages'][0]['objective'],fixed=previous,
                       locked_id=identity(incumbent,q),saving=old['objective']-previous,
                       joint=joint['final'],gap=joint['final']-previous,result=outcome(joint['final']-previous),
                       e1=parts['e1'],e2=parts['e2'],pool_cost=parts['pool_cost'],
                       changed_orders=parts['changed_orders'],wall=elapsed,
                       iterations=rec['iterations'],late=int(elapsed>cfg['seconds']),
                       cutoff=int(any(st['cutoff'] for st in rec['stages'])))


def subsets(records):
    for tag in ('focus','half','same','original180'):
        yield tag,[r for r in records if r[tag]]
    yield 'overlap',[r for r in records if r['same'] and r['half']]
    yield 'other',[r for r in records if not r['focus']]
    yield 'all',records
    for field in ('scenario','pct'):
        for value in sorted({r[field] for r in records}):
            block = [r for r in records if r[field]==value]
            yield 'focus_'+str(value),[r for r in block if r['focus']]
            yield 'all_'+str(value),block


def groups(runs):
    totals = ('control','historical_gap','v6_gap','v6','final','objective_delta','e1','e2','pool_cost',
              'saving','saved_e1','saved_e2','saved_pool','v6_trucks','final_trucks','v6_pool','final_pool',
              'v6_vans','final_vans','late','baseline_same')
    for scope,records in subsets(runs):
        for arm in ARMS:
            block = [r for r in records if r['arm']==arm]
            if not block:
                continue
            out = dict(scope=scope,arm=arm,n=len(block),max_wall=max(r['wall'] for r in block),
                       mean_wall=mean(r['wall'] for r in block),max_iterations=max(r['iterations'] for r in block),
                       cutoff=sum(bool(r['cutoffs']) for r in block),map_retained=sum(not r['map_changes'] for r in block),
                       more_trips=sum(r['final_trucks']>r['v6_trucks'] for r in block),
                       fewer_trips=sum(r['final_trucks']<r['v6_trucks'] for r in block),
                       loss_cost=sum(r['objective_delta'] for r in block if r['result']=='loss'),
                       **{n:sum(r[n] for r in block) for n in totals})
            out['gap_pct'] = 100*out['objective_delta']/out['control']
            for name in ('historical','v6',*NAMES):
                values = [r[name+'_gap'] for r in block]
                out[name+'_gap'] = sum(values)
                if name in NAMES:
                    out[name+'_saving'] = sum(r[name+'_saving'] for r in block)
                scores = Counter(outcome(x) for x in values)
                for result in ('win','tie','loss'):
                    out[name+'_'+result] = scores[result]
            for name in ('win','tie','loss'):
                out['vs_historical_'+name] = sum(r['vs_historical']==name for r in block)
                out['vs_prefix_'+name] = sum(outcome(-r['saving'])==name for r in block)
            yield out


def summarize(pairs):
    result = {}
    for scope,block in subsets(pairs):
        if not block:
            continue
        result[scope] = dict(n=len(block),same_cost=sum(r['same_cost'] for r in block),
            same_final=sum(r['same_final'] for r in block),same_prefix=sum(r['same_prefix'] for r in block),
            both_loss=sum(r['both_loss'] for r in block),
            either_loss=sum(any(r[a+'_result']=='loss' for a in ARMS) for r in block),
            both_win=sum(all(r[a+'_result']=='win' for a in ARMS) for r in block))
    return result


def verify(root):
    cfg = plan()
    require(read(root/'plan.json')==cfg,'Release changed')
    inputs = verified_inputs()
    for arm in ARMS:
        folder = root/arm/'routes'
        require({p.stem for p in folder.glob('*.json')}=={j['key'] for j in cfg['tasks']},folder)
    jobs,stages,events,pairs = [],[],[],[]
    for i,j in enumerate(cfg['tasks'],1):
        runs,steps,trucks,pair = inspect(root,j,cfg,inputs)
        jobs.extend(runs)
        stages.extend(steps)
        events.extend(trucks)
        pairs.append(pair)
        if i%70==0:
            print(i,'cases checked',flush=True)
    focus = sorted((r for r in pairs if r['focus']),key=lambda r:-r['historical_gap'])
    extras = [r for r in pairs if (not r['same_final'] or any(
              r[a+'_result']=='loss' or r[a+'_vs_historical']=='loss' or r[a+'_cutoffs'] for a in ARMS))]
    require(len(focus)==37 and len(pairs)==280 and len(jobs)==560 and len(stages)==2240,'Incomplete release')
    locked = list(locked_comparison(root,cfg,inputs,jobs))
    require(len(locked)==74,'Incomplete locked probe')
    return {'runs.csv':csv(jobs),'stages.csv':csv(stages),'pairs.csv':csv(pairs),'locked.csv':csv(locked),
            'focus37.csv':csv(focus),'trucks.csv':csv(events),'groups.csv':csv(list(groups(jobs))),
            'exceptions.csv':csv(extras),'stability.json':json_bytes(summarize(pairs))}


def report(root,check):
    output_files(root/'audit',verify(root),check)
    files = {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
             if p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(root).parts}
    sources = {n:source(n) for n in (*AUDITORS,'audit_routes','audit_full_load','probe_routes')}
    output_files(root/'evidence',{'files.json':json_bytes(files),'modules.json':json_bytes(sources)},check)
    print(len(files),'files checked' if check else 'files indexed',flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    report(args.root,args.check)
