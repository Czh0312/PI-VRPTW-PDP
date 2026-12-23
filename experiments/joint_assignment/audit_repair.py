"""Verify V9 from physical routes, charged work, admission logs and sealed V7/V8 references."""
import argparse
from collections import Counter
import json
from math import ceil
from pathlib import Path
from statistics import mean

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_vans, run_repair
from .audit_gap import AUDITORS, DATA, csv, excess, ledger, matrices, outcome, output_files
from .audit_routes import measure
from .common import EPS
from .gap_panel import problem, read, require, route, sha, source
from .probe_repair import depth_probe, pressure_trace
from .run_repair import ARMS, V7, V8
from .stable_seed import identity, signature

STAGES = ('rebuild','bands','layout','exchange','partners')
TERMS = ('screened','local_trials','projections','decodes','partner_trials')


def work(rec):
    return (rec['counts'],[(s['objective'],s['evaluated'],
             signature(s['snapshot']) if s['snapshot'] else None) for s in rec['stages']])


def check_run(rec,j,arm,p):
    key = j['key']
    q = p.with_options(free_assignment=True,pool_max=j['cap'])
    prefix = rec['prefix']
    first,_ = audit_vans.check_run(dict(prefix,job=j,arm=arm,first_sha256=None),j,arm,p)
    base = prefix['result']
    r = rec['result']
    info,c = r['info'],rec['counts']
    final = measure(q,r,j)
    require(rec['arm']==arm and rec['job']==j and j['policy']=='joint' and
            info['seed']==j['seed'] and info['free_assignment'] and info['partial_collection'] and
            r['solver_module']=='experiments.joint_assignment.repair_search' and info['method']=='repair_v9'
            and rec['final_id']==identity(r,q) and 0<rec['cpu']<=rec['wall']+.01 and
            prefix['wall']<=info['runtime']<=rec['wall'] and info['dispatch']==c and
            all(isinstance(x,int) and x>=0 for x in c.values()) and
            c['evaluated']==sum(c.get(term,0) for term in TERMS) and
            first['iterations']+c['evaluated']==info['iterations']==info['evaluations']<=100000,key)
    entries = info['incumbent_history']
    earlier = base['info']['incumbent_history']
    require(entries[:len(earlier)]==earlier,key)
    gains = entries[len(earlier):]
    elapsed,cost = prefix['wall'],first['objective']
    for move in gains:
        require(elapsed<=move['seconds']<=info['runtime'] and move['objective']<cost-EPS,key)
        elapsed,cost = move['seconds'],move['objective']
    require(abs(cost-final['objective'])<EPS and abs(cost-info['objective'])<EPS and
            (gains or rec['final_id']==prefix['final_id']),key)
    stages = rec['stages']
    require(tuple(s['stage'] for s in stages)==STAGES and stages[-1]['evaluated']==c['evaluated'] and
            rec['cutoff']==(prefix['cutoff'] or stages[-1]['cutoff']),key)
    elapsed,last,used = prefix['wall'],first['objective'],0
    checkpoints = {}
    for s in stages:
        name,snap = s['stage'],s['snapshot']
        require(elapsed<=s['elapsed']<=info['runtime'] and used<=s['evaluated']<=c['evaluated']
                and s['objective']<=last+EPS and (snap is not None)==(
                    name!=STAGES[-1] and s['objective']<last-EPS),key)
        if s['elapsed']>=j['seconds']-run_repair.repair_search.MARGIN or first['iterations']+s['evaluated']>=100000:
            require(s['cutoff'],key)
        if snap is not None:
            value = measure(q,snap,j,True)
            require(abs(value['objective']-s['objective'])<EPS,key)
            if name=='rebuild':
                require(snap['assignment']==base['assignment'],key)
        expected = [m['objective'] for m in gains if m['seconds']<=s['elapsed']]
        require(abs((expected[-1] if expected else first['objective'])-s['objective'])<EPS,key)
        elapsed,last,used = s['elapsed'],s['objective'],s['evaluated']
        checkpoints[name] = last
    require(abs(last-cost)<EPS,key)
    row = dict(key=key,arm=arm,scenario=j['scenario'],case=j['case'],pct=j['labels'][0],cap=j['cap'],
               wall=rec['wall'],cpu=rec['cpu'],prefix_wall=prefix['wall'],cutoff=int(rec['cutoff']),
               late=int(rec['wall']>j['seconds']),iterations=info['iterations'],prefix_work=first['iterations'],
               **{term:c.get(term,0) for term in TERMS},prefix_id=prefix['final_id'],final_id=rec['final_id'],
               prefix=first['objective'],**checkpoints,**final)
    return row,ledger(arm,j,r)


def compare(j,records,refs,prior,cfg):
    key = j['key']
    p = problem(j)
    matrices(p,rows(DATA/j['file']))
    q = p.with_options(free_assignment=True,pool_max=j['cap'])
    tags = dict(key=key,scenario=j['scenario'],case=j['case'],pct=j['labels'][0],cap=j['cap'],
                **{tag:int(key in cfg[tag]) for tag in ('focus','affected','six','prior')})
    detail,events = [],[]
    for arm,rec in records.items():
        row,logs = check_run(rec,j,arm,p)
        events.extend(logs)
        ref = prior[key,arm]
        a,b = [audit_vans.historic(root,refs[root],route(root,arm,j)) for root in (V7,V8)]
        old,base = [measure(q,r['result'],j) for r in (a,b)]
        require(all(abs(float(ref[name])-v['objective'])<EPS for name,v in [('v7',old),('v8',base)])
                and b['final_id']==identity(b['result'],q),key)
        prefix_match = int(b['final_id']==row['prefix_id'] and b['counts']==rec['prefix']['counts']
                           and abs(base['objective']-row['prefix'])<EPS)
        change = excess(j,old,base)
        shifts = dict(tags,prefix_match=prefix_match,v7=old['objective'],v8=base['objective'],
                      locked_v8=float(ref['locked']),old_gap=change['objective_delta'],
                      old_orders=change['changed_orders'],old_e1=change['e1'],old_e2=change['e2'],
                      old_pool=change['pool_cost'],v7_id=a['final_id'])
        for label,control,r in [('v7',old,a),('v8',base,b)]:
            d = excess(j,control,row)
            shifts.update({label+'_'+n:d[n] for n in ('changed_orders','e1','e2','pool_cost','trucks_delta','vans_delta')})
            shifts[label+'_new_partners'] = audit_vans.changes(r['result'],rec['result'])
        for name in ('v7','v8','locked_v8'):
            gap = row['objective']-shifts[name]
            shifts[name+'_gap'] = gap
            shifts['vs_'+name] = outcome(gap)
        shifts['trace'] = '|'.join(m['stage'] for m in
            rec['result']['info']['incumbent_history'][len(rec['prefix']['result']['info']['incumbent_history']):])
        detail.append({**row,**shifts})
    a,b = detail
    left,right = (records[arm] for arm in ARMS)
    pair = dict(tags,same_final=int(a['final_id']==b['final_id']),
                same_cost=int(abs(a['objective']-b['objective'])<EPS),
                same_work=int(work(left)==work(right) and left['prefix']['counts']==right['prefix']['counts']),
                prefix_match=a['prefix_match']*b['prefix_match'],cutoff=a['cutoff']+b['cutoff'],
                late=a['late']+b['late'],old_stable=int(a['v7_id']==b['v7_id']))
    for r in detail:
        for name in ('objective','v7','v8','vs_v7','vs_v8','vs_locked_v8','v7_gap','v8_gap','wall','iterations'):
            pair[r['arm']+'_'+name] = r[name]
    return detail,events,pair


def check_gate(log):
    readings = log['readings']
    elapsed = 0.
    for n,s in enumerate(readings):
        require(s['cores']>=1 and s['load']>=0 and
                (s['busy'] is None or 0<=s['busy']<=100) and
                s['slots']==run_repair.capacity(s['load'],s['busy'],s['cores'],log['slow']) and
                elapsed<s['elapsed'] and (n==len(readings)-1 or s['slots']==0),'Admission sample')
        elapsed = s['elapsed']
    require(readings and log['slots']==readings[-1]['slots'] and
            log['wait']==elapsed<=log['idle'] and
            (log['slots'] or elapsed>=run_repair.MAX_WAIT),'Admission decision')


def admissions(root,cfg,data):
    jobs = [(a,j['key']) for a in ARMS for j in run_repair.sequence(cfg,a)]
    samples,summary = [],[]
    index = {(r['arm'],r['key']):r for r in data}
    slow = resumed = False
    for n,path in enumerate(sorted((root/'admission').glob('*.json'))):
        log = read(path)
        check_gate(log)
        a = log['arm']
        require(path.name==f'{n:04}.json' and log['slow']==slow and log['resumed']==resumed
                and jobs and jobs[0]==(a,log['next_key']),path)
        results = log['results']
        batch = [(a,r['key']) for r in results]
        require(batch==[(arm,k) for arm,k in jobs[:log['slots']] if arm==a],path)
        for r in results:
            item = index[a,r['key']]
            require(r['wall']<=log['elapsed'] and
                    all(item[f]==r[f] for f in ('wall','cpu','cutoff')),path)
        readings = log['readings']
        samples.extend(dict(wave=n,arm=a,sample=i,**s) for i,s in enumerate(readings))
        summary.append(dict(wave=n,arm=a,first=log['next_key'],n=len(batch),slots=log['slots'],
                            attempts=len(readings),slow=int(slow),resumed=int(resumed),wait=log['wait'],
                            idle=log['idle'],elapsed=log['elapsed'],peak=max((r['wall'] for r in results),default=0.),
                            load=readings[-1]['load'],busy=readings[-1]['busy'],
                            cutoff=sum(r['cutoff'] for r in results)))
        del jobs[:len(batch)]
        resumed = not log['slots']
        slow = resumed or run_repair.slowed(results)
    require(not jobs and not resumed,'Unfinished or deferred tasks')
    return summary,samples


def summarize(data):
    for arm in ARMS:
        for tag in ('focus','affected','six','prior','strict','mixed',50,60,80,100,'all'):
            def member(row):
                if tag in ('focus','affected','six','prior'):
                    return row[tag]
                return tag=='all' or row['scenario']==tag or row['pct']==tag
            part = [r for r in data if r['arm']==arm and member(r)]
            for ref in ('v7','v8','locked_v8'):
                total = sum(r[ref] for r in part)
                amount = sum(r['objective'] for r in part)
                counts = Counter(r['vs_'+ref] for r in part)
                yield dict(arm=arm,group=tag,baseline=ref,n=len(part),win=counts['win'],tie=counts['tie'],
                           loss=counts['loss'],saving=total-amount,percent=100.*(total-amount)/total,
                           total=total,v9=amount,cutoff=sum(r['cutoff'] for r in part),
                           late=sum(r['late'] for r in part),max_wall=max(r['wall'] for r in part),
                           p95_wall=sorted(r['wall'] for r in part)[ceil(.95*len(part))-1],
                           avg_wall=mean(r['wall'] for r in part),max_work=max(r['iterations'] for r in part))


def gains(data):
    for arm in ARMS:
        for group in ('focus','all'):
            part = [r for r in data if r['arm']==arm and (group=='all' or r['focus'])]
            previous = 'prefix'
            for stage in STAGES:
                savings = [r[previous]-r[stage] for r in part]
                yield dict(arm=arm,group=group,stage=stage,n=len(part),
                           improved=sum(value>EPS for value in savings),saving=sum(savings))
                previous = stage


def stability(pairs,data,waves,samples):
    stats = {}
    for tag in ('focus','affected','six','prior','all'):
        part = [r for r in pairs if tag=='all' or r[tag]]
        stats[tag] = dict(n=len(part),**{f:sum(r[f] for r in part) for f in
                           ('same_final','same_work','same_cost','prefix_match','cutoff','late','old_stable')})
    stats['admission'] = dict(waves=len(waves),samples=len(samples),waits=sum(s['slots']==0 for s in samples),
                              by_slots={s:sum(w['slots']==s for w in waves) for s in range(4)},
                              delayed=sum(w['attempts']>1 for w in waves),slow=sum(w['slow'] for w in waves),
                              resumed=sum(w['resumed'] for w in waves),max_busy=max(s['busy'] or 0 for s in samples),
                              high_cpu=sum((s['busy'] or 0)>=65 for s in samples),
                              high_load=sum(s['load']>=1.25*s['cores'] for s in samples),
                              max_load=max(s['load'] for s in samples),max_wait=max(w['wait'] for w in waves),
                              idle=sum(w['idle'] for w in waves),active=sum(w['elapsed'] for w in waves))
    stats['complete'] = all(not r['cutoff'] and not r['late'] and r['prefix_match'] and
                            r['same_work'] and r['same_cost'] and r['same_final'] for r in pairs)
    stats['runs'] = dict(n=len(data),mean_wall=mean(r['wall'] for r in data),max_wall=max(r['wall'] for r in data),
                         p95_wall=sorted(r['wall'] for r in data)[ceil(.95*len(data))-1],
                         max_work=max(r['iterations'] for r in data))
    return stats


def verify(root):
    cfg = read(root/'plan.json')
    require(cfg==run_repair.plan(),'Run plan')
    refs = {f:read(f/'evidence/files.json') for f in (V7,V8)}
    prior = {(r['key'],r['arm']):r for r in rows(V8/'audit/comparisons.csv')}
    require(len(prior)==560 and all(int(r['cutoff'])==int(r['late'])==0 for r in prior.values()),V8)
    data,events,pairs = [],[],[]
    for j in cfg['tasks']:
        records = {a:read(route(root,a,j)) for a in ARMS}
        run,logs,pair = compare(j,records,refs,prior,cfg)
        data.extend(run)
        events.extend(logs)
        pairs.append(pair)
    require(len(data)==len(list(root.glob('*/routes/*.json')))==560,'Unexpected run count')
    waves,samples = admissions(root,cfg,data)
    stats = stability(pairs,data,waves,samples)
    exceptions = [p for p in pairs if p['cutoff'] or p['late'] or
                  not all(p[tag] for tag in ('same_final','same_cost','same_work','prefix_match')) or
                  any(p[a+'_vs_'+v]=='loss' for a in ARMS for v in ('v7','v8'))]
    focus = sorted((r for r in data if r['focus']),key=lambda r:(r['arm'],-r['old_gap']))
    largest = max((r for r in focus if r['arm']=='forward'),key=lambda r:r['old_gap'])
    j = next(j for j in cfg['tasks'] if j['key']==largest['key'])
    old,base,new = [read(route(source_root,'forward',j))['result'] for source_root in (V7,V8,root)]
    truck_demo = [row for version,r in [('v7',old),('v8',base),('v9',new)] for row in ledger(version,j,r)]
    steps = []
    for r in focus:
        previous = r['prefix']
        line = {k:r[k] for k in ('key','arm','v7','v8','objective','old_gap','v7_gap','v8_gap','old_orders',
                                 'old_e1','old_e2','old_pool','v8_changed_orders','v8_new_partners',
                                 'v8_e1','v8_e2','v8_pool_cost','v8_trucks_delta','v8_vans_delta')}
        for stage in STAGES:
            line['saved_'+stage] = previous-r[stage]
            previous = r[stage]
        steps.append(dict(line,trace=r['trace'],wall=r['wall'],cutoff=r['cutoff']))
    return {'runs.csv':csv(data),'pairs.csv':csv(pairs),'trucks.csv':csv(events),
            'fifteen.csv':csv(steps),'depth.csv':csv(list(depth_probe(j,old,base))),
            'largest.csv':csv(truck_demo),'simulated.csv':csv(list(pressure_trace())),
            'groups.csv':csv(list(summarize(data))),'gains.csv':csv(list(gains(data))),
            'exceptions.csv':csv(exceptions) if exceptions else csv(pairs[:1]).splitlines(keepends=True)[0],
            'affected.csv':csv([r for r in pairs if r['affected']]),
            'stability.json':json_bytes(stats),'admission.csv':csv(waves),'samples.csv':csv(samples)}


def report(root,check):
    files = verify(root)
    output_files(root/'audit',files,check)
    digest = {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
              if p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(root).parts}
    modules = {n:source(n) for n in (*AUDITORS,'audit_routes','audit_vans','probe_repair','audit_repair')}
    output_files(root/'evidence',{'files.json':json_bytes(digest),'modules.json':json_bytes(modules)},check)
    print(len(digest),'files checked' if check else 'files indexed',flush=True)
    if not json.loads(files['stability.json'])['complete']:
        raise ValueError('Evidence retained. Incomplete search or unstable pair, see audit/exceptions.csv')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    report(args.root,args.check)
