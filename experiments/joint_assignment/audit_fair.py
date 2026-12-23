"""Rebuild both V9 arms, the two independent transport ledgers and all paired comparisons."""
import argparse
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import mean

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_repair, audit_vans, fair_panel, run_fair
from .audit_gap import (AUDITORS, DATA, check_first, csv, excess, ledger, matrices,
                        outcome, output_files)
from .audit_routes import measure
from .common import EPS
from .fair_panel import ARMS, V9, key
from .gap_panel import caps, problem, read, require, route, sha, source
from .stable_seed import identity, signature

STAGES = ('rebuild','bands','layout','exchange')


def check_locked(rec,j,arm,p,paid,code):
    """Check all clocks and evaluations, including the ALNS's non-iteration evaluations."""
    k = j['key']
    seed = paid['result']
    home = seed['assignment']
    q = p.with_options(free_assignment=True,pool_max=j['cap']).assigned(home)
    prefix = rec['prefix']
    first,_ = audit_vans.check_run(dict(prefix,job=j,arm=arm,first_sha256=code),j,arm,p,paid,code)
    r,counts = rec['result'],rec['counts']
    info = r['info']
    charge = paid['wall']
    used = first['evaluated']+counts['evaluated']
    require(rec['arm']==arm and rec['job']==j and j['policy']=='sequential' and
            r['assignment']==home and rec['first_sha256']==code and rec['first_seconds']==charge and
            r['solver_module']=='experiments.joint_assignment.locked_repair' and info['method']=='locked_repair_v9'
            and not info['free_assignment'] and info['partial_collection'] and info['seed']==j['seed']
            and rec['final_id']==identity(r,q) and 0<rec['cpu']<=rec['wall']-charge+.01
            and charge<prefix['wall']<=info['runtime']<=rec['wall'] and info['dispatch']==counts and
            all(isinstance(v,int) and v>=0 for v in counts.values()) and
            counts['evaluated']==sum(counts.get(t,0) for t in audit_repair.TERMS if t!='partner_trials')
            and not counts.get('partner_trials') and
            info['iterations']==seed['info']['iterations']+used<=100000 and
            info['evaluations']==seed['info']['evaluations']+used<=100000,k)
    final = measure(q,r,j)
    h = info['incumbent_history']
    earlier = prefix['result']['info']['incumbent_history']
    require(h[:len(earlier)]==earlier,k)
    moves = h[len(earlier):]
    elapsed,price = prefix['wall'],first['objective']
    for move in moves:
        require(move['stage'] not in ('partners','cross') and elapsed<=move['seconds']<=info['runtime']
                and move['objective']<price-EPS,k)
        elapsed,price = move['seconds'],move['objective']
    stages = rec['stages']
    require(abs(final['objective']-price)<EPS and abs(price-info['objective'])<EPS and
            (moves or rec['final_id']==prefix['final_id']) and tuple(s['stage'] for s in stages)==STAGES
            and rec['cutoff']==(prefix['cutoff'] or stages[-1]['cutoff']),k)
    elapsed,last,n = prefix['wall'],first['objective'],0
    for step in stages:
        name,snap = step['stage'],step['snapshot']
        at = [m['objective'] for m in moves if m['seconds']<=step['elapsed']]
        require(n<=step['evaluated']<=counts['evaluated'] and elapsed<=step['elapsed']<=info['runtime'] and
                abs((at[-1] if at else first['objective'])-step['objective'])<EPS and
                (snap is not None)==(step['objective']<last-EPS and name!='exchange'),k)
        if snap is not None:
            require(snap['assignment']==home and abs(measure(q,snap,j,True)['objective']-step['objective'])<EPS,k)
        if step['elapsed']>=j['seconds']-run_fair.repair_search.MARGIN:
            require(step['cutoff'],k)
        elapsed,last,n = step['elapsed'],step['objective'],step['evaluated']
    require(n==counts['evaluated'] and abs(last-price)<EPS,k)
    return final,ledger(arm,j,r)


def check_record(rec,j,arm,p,paid=None,code=None):
    if j['policy']=='joint':
        require(paid is None and code is None and rec['first_sha256'] is None and rec['first_seconds']==0,j['key'])
        final,events = audit_repair.check_run(rec,j,arm,p)
    else:
        final,events = check_locked(rec,j,arm,p,paid,code)
    info = rec['result']['info']
    charge = rec['first_seconds']
    prefix = rec['prefix']
    work = prefix['counts']['evaluated']+rec['counts']['evaluated']
    first = paid['result']['info'] if paid else {}
    require(info['evaluations']==first.get('evaluations',0)+work and
            info['iterations']==first.get('iterations',0)+work,j['key'])
    fields = ('objective','pool','transport','packaging','e1_km','e2_km','assignment','d_stops','p_stops',
              'trucks','vans','used_sites','radial','paired','single_vans')
    row = dict(arm=arm,key=j['key'],policy=j['policy'],scenario=j['scenario'],case=j['case'],pct=j['labels'][0],
               cap=j['cap'],first_sha256=code,first_seconds=charge,schedule_seconds=rec['wall']-charge,
               wall=rec['wall'],cpu=rec['cpu']+(paid['cpu'] if paid else 0.),late=int(rec['wall']>j['seconds']),
               cutoff=int(rec['cutoff']),first_iterations=first.get('iterations',0),iterations=info['iterations'],
               first_evaluations=first.get('evaluations',0),schedule_evaluations=work,evaluations=info['evaluations'],
               prefix_id=prefix['final_id'],final_id=rec['final_id'],prefix=prefix['result']['info']['objective'],
               **{s['stage']:s['objective'] for s in rec['stages']},**{k:final[k] for k in fields})
    return row,events


def freight(root,cfg,codes):
    paid,summary,records = {},[],{}
    old = audit_vans.BASE
    old_index = read(old/'evidence/files.json')
    for j in cfg['first']:
        k = key(j)
        p = problem(j)
        matrices(p,rows(DATA/j['file']))
        old_rec = audit_vans.historic(old,old_index,caps.first_path(old,j))
        prior = old_rec['result']['assignment']
        q = p.with_options(free_assignment=True,pool_max=p.total,objective='transport')
        row = dict(input=k,case=j['case'],scenario=j['scenario'])
        for a in ARMS:
            rec,code = check_first(root/a,j,p)
            r = rec['result']
            info = r['info']
            require(code==codes[a][k] and code!=old_index[caps.first_path(Path(),j).as_posix()] and
                    0<rec['cpu']<=rec['wall']+.01 and 0<rec['wall']<j['seconds'] and r['feasible'] and
                    info['partial_collection'] and info['objective_mode']=='transport' and
                    info['pool_max']==j['boxes'] and max(info['iterations'],info['evaluations'])<=cfg['freight_iterations'],k)
            paid[a,k] = rec
            records[a,j['key']] = dict(wall=rec['wall'],cpu=rec['cpu'],cutoff=False,sha256=code)
            row.update({a+'_'+name:value for name,value in dict(
                seconds=rec['wall'],cpu=rec['cpu'],iterations=info['iterations'],evaluations=info['evaluations'],
                cost=info['objective'],assignment=signature(r['assignment']),route=identity(r,q),
                changed_from_archive=sum(r['assignment'][c]!=s for c,s in prior.items()),sha256=code).items()})
        left,right = (paid[a,k]['result']['assignment'] for a in ARMS)
        require(codes['forward'][k]!=codes['reverse'][k],k)
        row.update(changed_orders=sum(right[c]!=s for c,s in left.items()),
                   same_route=int(row['forward_route']==row['reverse_route']),
                   same_cost=int(abs(row['forward_cost']-row['reverse_cost'])<EPS),
                   same_iterations=int(row['forward_iterations']==row['reverse_iterations']))
        summary.append(row)
    return paid,summary,records


def check_admission(log):
    """Keep raw readings. Allow sub-micropercentage error only at the two endpoints.

    Differences of cumulative CPU counters can put idle just above total.
    Replaying the sealed gate on the bounded copy must select the same slots.
    """
    bounded = []
    rounded = 0
    for s in log['readings']:
        busy = s['busy']
        if busy is not None and not 0<=busy<=100:
            require(-1e-6<=busy<=100+1e-6,'Invalid CPU reading')
            require(s['slots']==fair_panel.run_repair.capacity(s['load'],busy,s['cores'],log['slow']),
                    'Unreproducible raw admission')
            s = dict(s,busy=max(0.,min(100.,busy)))
            rounded += 1
        bounded.append(s)
    audit_repair.check_gate(dict(log,readings=bounded))
    return rounded


def check_waves(root,cfg,stage,index):
    """Account for every admitted job, including its raw file and measured wall time."""
    todo = [(a,j['key']) for a in ARMS for j in fair_panel.wave_order(cfg,stage,a)]
    require(len(todo)==len(index),stage)
    slow = resumed = False
    result = []
    for n,path in enumerate(sorted((root/stage).glob('*.json'))):
        log = read(path)
        rounded = check_admission(log)
        a = log['arm']
        require(path.name==f'{n:04}.json' and log['slow']==slow and log['resumed']==resumed and
                todo and todo[0]==(a,log['next_key']),path)
        batch = log['results']
        jobs = [(a,r['key']) for r in batch]
        require(jobs==[(arm,k) for arm,k in todo[:log['slots']] if arm==a],path)
        for r in batch:
            require(r['wall']<=log['elapsed'] and dict(key=r['key'],**index[a,r['key']])==r,path)
        samples = log['readings']
        result.append(dict(stage=stage,wave=n,arm=a,n=len(batch),slots=log['slots'],resumed=int(resumed),
                           attempts=len(samples),roundoff_samples=rounded,slow=int(slow),wait=log['wait'],idle=log['idle'],
                           elapsed=log['elapsed'],load=samples[-1]['load'],busy=samples[-1]['busy'],
                           peak_load=max(s['load'] for s in samples),peak_busy=max(s['busy'] or 0 for s in samples),
                           cutoff=sum(r['cutoff'] for r in batch)))
        del todo[:len(batch)]
        resumed = not log['slots']
        slow = resumed or fair_panel.slowed(batch)
    require(not todo and not resumed,stage)
    return result


def compare(j,arm,joint,fixed,records,old,tags):
    f,s = records
    d = excess(j,fixed,joint)
    x,y = joint['objective'],fixed['objective']
    gap = x-y
    reference = float(old['locked_v8'])
    freight_gain = reference-fixed['prefix']
    schedule_gain = fixed['prefix']-y
    require(abs(gap-(x-reference+freight_gain+schedule_gain))<EPS and
            abs(d['objective_delta']-gap)<EPS and schedule_gain>=-EPS,j['key'])
    return dict(tags,arm=arm,joint=x,sequential=y,gap=gap,result=outcome(gap),
                locked_archive=reference,old_gap=x-reference,freight_gain=freight_gain,
                locked_gain=schedule_gain,joint_gain=joint['prefix']-x,
                prefix_gap=joint['prefix']-fixed['prefix'],locked_before=fixed['prefix'],
                joint_before=joint['prefix'],new_partners=audit_vans.changes(f['result'],s['result']),
                joint_pool=joint['pool'],locked_pool=fixed['pool'],joint_trucks=joint['trucks'],
                locked_trucks=fixed['trucks'],joint_vans=joint['vans'],locked_vans=fixed['vans'],
                unmodified_v9=int(joint['final_id']==old['final_id'] and
                                  abs(x-float(old['objective']))<EPS and joint['iterations']==int(old['iterations'])),
                paid_wall=fixed['first_seconds'],fixed_wall=fixed['wall'],joint_wall=joint['wall'],
                cutoff=joint['cutoff']+fixed['cutoff'],late=joint['late']+fixed['late'],**d)


def paired(root,cfg,j,sj,paid,codes,old,transport,index):
    k = j['key']
    p = problem(j)
    require(key(j)==key(sj) and j['cap']==sj['cap'] and p.total==j['boxes'],k)
    tags = dict(key=k,scenario=j['scenario'],case=j['case'],pct=j['labels'][0],cap=j['cap'],
                **{t:int(k in cfg[t]) for t in ('focus','prior','six','affected')},
                first_changed=transport['changed_orders'],first_same_route=transport['same_route'])
    runs,detail,trucks,raw = [],[],[],{}
    for a in ARMS:
        group = []
        for task in (j,sj):
            locked = task['policy']=='sequential'
            path = route(root,a,task)
            r = read(path)
            seed = paid[a,key(task)] if locked else None
            code = codes[a][key(task)] if locked else None
            row,log = check_record(r,task,a,p,seed,code)
            index[a,task['key']] = dict(wall=row['schedule_seconds'],cpu=r['cpu'],
                                        cutoff=r['cutoff'],sha256=sha(path))
            runs.append(row)
            trucks.extend(log)
            raw[a,task['policy']] = r
            group.append(r)
        delta = compare(j,a,runs[-2],runs[-1],group,old[k,a],tags)
        # Both routes must survive the same free-assignment replay.
        q = p.with_options(free_assignment=True,pool_max=j['cap'])
        require(abs(measure(q,group[1]['result'],sj,True)['objective']-delta['sequential'])<EPS,k)
        detail.append(delta)
    pair = dict(tags)
    for method in ('joint','sequential'):
        left,right = (raw[arm,method] for arm in ARMS)
        def work(r):
            return (r['prefix']['counts'],audit_repair.work(r))
        pair[method+'_same_final'] = int(left['final_id']==right['final_id'])
        pair[method+'_same_cost'] = int(abs(left['result']['info']['objective']-right['result']['info']['objective'])<EPS)
        pair[method+'_same_schedule_work'] = int(work(left)==work(right))
    for row in detail:
        for field in ('joint','sequential','gap','result','changed_orders','e1','e2','pool_cost',
                      'freight_gain','locked_gain','joint_gain','paid_wall','fixed_wall','joint_wall'):
            pair[row['arm']+'_'+field] = row[field]
    losses = sum(t['result']=='loss' for t in detail)
    pair.update(loss_rounds=losses,both_loss=int(losses==2),any_loss=int(losses>0),
                same_result=int(detail[0]['result']==detail[1]['result']),
                cutoff=sum(r['cutoff'] for r in detail),late=sum(r['late'] for r in detail))
    return runs,detail,pair,trucks


def summarize(data):
    for a in ARMS:
        for tag in ('all','strict','mixed',50,60,80,100,'focus','six','prior','affected','same','changed',
                    'stable_freight_map','unstable_freight_map','loss'):
            def include(row):
                if tag in ('focus','prior','six','affected'):
                    return row[tag]
                if tag in ('same','changed'):
                    return bool(row['changed_orders'])==(tag=='changed')
                if tag in ('stable_freight_map','unstable_freight_map'):
                    return bool(row['first_changed'])==(tag=='unstable_freight_map')
                return tag=='all' or tag==row['scenario'] or tag==row['pct'] or tag=='loss' and row['result']=='loss'
            part = [r for r in data if r['arm']==a and include(r)]
            if not part:
                continue
            counts = Counter(r['result'] for r in part)
            x,y = (sum(r[f] for r in part) for f in ('joint','sequential'))
            yield dict(arm=a,group=tag,n=len(part),win=counts['win'],tie=counts['tie'],loss=counts['loss'],
                       saving=y-x,percent=100.*(y-x)/y,joint=x,sequential=y,**{field:sum(r[field] for r in part)
                       for field in ('e1','e2','pool_cost','freight_gain','locked_gain','joint_gain','cutoff','late')})


def progress(data,runs):
    """Compare the unchanged joint solution to three successive control costs."""
    for a in ARMS:
        group = [d for d in data if d['arm']==a]
        controls = {r['key'].removesuffix('sequential')+'joint':r for r in runs
                    if r['arm']==a and r['policy']=='sequential'}
        previous = {r['key']:r['locked_archive'] for r in group}
        for stage in ('archive','prefix',*STAGES):
            costs = previous if stage=='archive' else {k:r[stage] for k,r in controls.items()}
            delta = [previous[k]-price for k,price in costs.items()]
            counts = Counter(outcome(r['joint']-costs[r['key']]) for r in group)
            if stage=='exchange':
                require(all(abs(costs[r['key']]-r['sequential'])<EPS for r in group),a)
            yield dict(arm=a,stage=stage,n=len(group),locked_cost=sum(costs.values()),
                       gain=sum(delta),improved=sum(d>EPS for d in delta),worse=sum(d<-EPS for d in delta),
                       joint_win=counts['win'],joint_tie=counts['tie'],joint_loss=counts['loss'])
            previous = costs


def stability(inputs,pairs,runs,waves):
    stats = dict(freight=dict(n=len(inputs),same_map=sum(t['changed_orders']==0 for t in inputs),
                              same_route=sum(t['same_route'] for t in inputs),same_cost=sum(t['same_cost'] for t in inputs)))
    fields = [f for f in pairs[0] if f.startswith(('joint_same','sequential_same'))]
    stats['pairs'] = dict(n=len(pairs),**{f:sum(p[f] for p in pairs) for f in fields+
                          ['same_result','both_loss','any_loss','cutoff','late']})
    for method in ('joint','sequential'):
        t = [r for r in runs if r['policy']==method]
        stats[method] = dict(n=len(t),mean_wall=mean(r['wall'] for r in t),
                             mean_first=mean(r['first_seconds'] for r in t),
                             mean_schedule=mean(r['schedule_seconds'] for r in t),
                             max_wall=max(r['wall'] for r in t),p95_wall=sorted(r['wall'] for r in t)[ceil(.95*len(t))-1],
                             max_evaluations=max(r['evaluations'] for r in t),max_iterations=max(r['iterations'] for r in t),
                             late=sum(r['late'] for r in t),cutoff=sum(r['cutoff'] for r in t))
    stats['admission'] = dict(waves=len(waves),idle=sum(t['idle'] for t in waves),
                              roundoff_samples=sum(t['roundoff_samples'] for t in waves),
                              elapsed=sum(t['elapsed'] for t in waves),max_wait=max(t['wait'] for t in waves),
                              waits=sum(t['attempts']-1 for t in waves),peak_busy=max(t['peak_busy'] for t in waves),
                              peak_load=max(t['peak_load'] for t in waves))
    return stats


def verify(root):
    from .probe_fair import review, routes_changed
    from . import check_shortlist
    cfg,settings = run_fair.settings(root)
    require(read(root/'dispatch.json')==settings,'Run settings')
    codes = read(root/'paid.json')
    paid,inputs,first_index = freight(root,cfg,codes)
    transport = {f['input']:f for f in inputs}
    source_data = V9/'audit/runs.csv'
    require(sha(source_data)==read(V9/'evidence/files.json')['audit/runs.csv'],source_data)
    old = {(r['key'],r['arm']):r for r in rows(source_data)}
    index = {}
    runs,data,pairs,events,probes,vans = [],[],[],[],[],[]
    for sj,j in zip(cfg['tasks'][::2],cfg['tasks'][1::2]):
        block,comparison,pair,logs = paired(root,cfg,j,sj,paid,codes,old,transport[key(j)],index)
        runs.extend(block)
        data.extend(comparison)
        pairs.append(pair)
        events.extend(logs)
        if pair['any_loss']:
            probes.extend(review(root,j,sj,{a:paid[a,key(j)] for a in ARMS}))
            for row in comparison:
                if row['result']=='loss':
                    a = row['arm']
                    vans.extend(routes_changed(j,a,*(read(route(root,a,t))['result'] for t in (j,sj))))
    require(len(runs)==len(list(root.glob('*/routes/*.json')))==1120 and
            len(paid)==len(list(root.glob('*/transport/*.json')))==140 and len(pairs)==280,root)
    waves = check_waves(root,cfg,'freight',first_index)+check_waves(root,cfg,'dispatch',index)
    stats = stability(inputs,pairs,runs,waves)
    stats['joint_reproduced'] = sum(r['unmodified_v9'] for r in data)
    stats['complete'] = not (stats['pairs']['cutoff'] or stats['pairs']['late'])
    losses = sorted((r for r in data if r['result']=='loss'),key=lambda r:-r['gap'])
    affected = {t['key'] for t in pairs if t['any_loss']}
    changes = [p for p in pairs if not p['sequential_same_final'] or not p['joint_same_final'] or
               p['first_changed'] or p['cutoff'] or p['late']]
    def table(items,example):
        return csv(items) if items else csv([example]).splitlines(keepends=True)[0]
    extra = {}
    if (root/'shortlist').exists():
        trials = list(check_shortlist.verify(root,cfg,data))
        if trials:
            extra['shortlist.csv'] = csv(trials)
    return {**extra,'runs.csv':csv(runs),'comparisons.csv':csv(data),'pairs.csv':csv(pairs),
            'progress.csv':csv(list(progress(data,runs))),
            'freight.csv':csv(inputs),'trucks.csv':csv(events),'groups.csv':csv(list(summarize(data))),
            'losses.csv':table(losses,data[0]),'loss_pairs.csv':table([r for r in pairs if r['key'] in affected],pairs[0]),
            'probes.csv':table(probes,dict(key='',arm='')),'changes.csv':table(changes,pairs[0]),
            'van_changes.csv':table(vans,dict(key='',arm='')),'admission.csv':csv(waves),'stability.json':json_bytes(stats)}


def report(root,check=False):
    import json
    tables = verify(root)
    output_files(root/'audit',tables,check)
    files = {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
             if p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(root).parts}
    modules = {n:source(n) for n in (*AUDITORS,'audit_routes','audit_vans','audit_repair','audit_fair','probe_fair','check_shortlist')}
    output_files(root/'evidence',{'files.json':json_bytes(files),'modules.json':json_bytes(modules)},check)
    print(len(files),'files checked' if check else 'files indexed',flush=True)
    require(json.loads(tables['stability.json'])['complete'],'Incomplete work retained in audit/changes.csv')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    report(args.root,args.check)
