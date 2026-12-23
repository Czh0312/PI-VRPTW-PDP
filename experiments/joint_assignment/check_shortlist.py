"""Post-hoc, independently timed test on V9 loss cases only. Never overwrite paired results."""
import argparse
from collections import Counter
from pathlib import Path
from time import perf_counter, process_time

from . import audit_repair, fair_panel, locked_repair, probe_fair, repair_search
from .audit_gap import outcome
from .audit_routes import measure
from .common import EPS
from .fair_panel import ARMS
from .gap_panel import caps, problem, read, require, route, source, threads
from .run_repair import admit
from .stable_seed import identity


def targets(root,cfg):
    chosen = []
    for sj,j in zip(cfg['tasks'][::2],cfg['tasks'][1::2]):
        losses = []
        for a in ARMS:
            joint,locked = [read(route(root,a,t)) for t in (j,sj)]
            require(joint['job']==j and locked['job']==sj,j['key'])
            losses.append(joint['result']['info']['objective']>locked['result']['info']['objective']+EPS)
        if any(losses):
            chosen.append(j)
    return dict(tasks=chosen,workers=1,top=2,source={n:source(n) for n in
                ('probe_fair','check_shortlist','repair_search','locked_repair')})


def propose(j):
    """No access to the freight, archived routes, comparator price or the other direction."""
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    start,cpu = perf_counter(),process_time()
    rec = repair_search.schedule(p)
    rec.update(job=j,cpu=process_time()-cpu)
    stop = start+j['seconds']-repair_search.MARGIN
    limit = repair_search.phase5.ITERATIONS-rec['result']['info']['iterations']
    counts = Counter(evaluated=0)
    candidates = []
    cutoff = rec['cutoff']
    price,winner = rec['result']['info']['objective'],rec['result']
    try:
        if cutoff:
            raise probe_fair.IncompleteProbe
        _,items = probe_fair.rank_maps(j,p,rec['prefix'],counts,limit,stop)
        ranked = probe_fair.ranked_queue(items)
        for r in ranked[:2]:
            probe_fair.available(counts,limit,stop)
            q = p.assigned(r['assignment'])
            best,_,stages,extra = locked_repair.refine(q,r['base'],start,stop,limit-counts['evaluated'])
            counts.update(extra)
            proposal = dict({k:v for k,v in best.items() if k not in ('audit','info')},assignment=r['assignment'])
            obj = measure(q,proposal,j,True)['objective']
            require(abs(stages[-1]['objective']-obj)<EPS,j['key'])
            candidates.append(dict(rank=r['rank'],initial=r['queue'],cost=obj,work=extra['evaluated'],
                                   result=proposal,elapsed=perf_counter()-start))
            if obj<price-EPS:
                price,winner = obj,proposal
            probe_fair.available(counts,limit,stop)
    except probe_fair.IncompleteProbe:
        cutoff = True
    require(abs(measure(p,winner,j,True)['objective']-price)<EPS,j['key'])
    return dict(job=j,initial=rec,counts=dict(counts),candidates=candidates,cost=price,
                cutoff=cutoff,final_id=identity(winner,p),wall=perf_counter()-start)


def run(root):
    cfg = fair_panel.plan()
    require(read(root/'plan.json')==cfg,root)
    dest = root/'shortlist'
    spec = targets(root,cfg)
    threads()
    if not dest.exists():
        dest.mkdir()
        caps.save(dest/'plan.json',spec)
    require(read(dest/'plan.json')==spec,dest)
    for a in ARMS:
        (dest/a/'routes').mkdir(parents=True,exist_ok=True)
        for j in (spec['tasks'] if a=='forward' else spec['tasks'][::-1]):
            path = route(dest,a,j)
            if path.exists():
                require(read(path)['job']==j,path)
                continue
            gate = admit(False)
            if not gate['slots']:
                raise SystemExit('Diagnostic deferred. Resume with the same command.')
            rec = propose(j)
            caps.save(path,dict(rec,arm=a,admission=gate))
            print(a,j['key'],round(rec['cost'],5),round(rec['wall'],3),'cut',rec['cutoff'],flush=True)


def verify(root,cfg,data):
    dest = root/'shortlist'
    spec = targets(root,cfg)
    require(spec==read(dest/'plan.json') and
            len(list(dest.glob('*/routes/*.json')))==2*len(spec['tasks']),dest)
    runs = {(r['key'],r['arm']):r for r in data}
    for j in spec['tasks']:
        k = j['key']
        p = problem(j)
        q = p.with_options(free_assignment=True,pool_max=j['cap'])
        for a in ARMS:
            r = read(route(dest,a,j))
            gate = r['admission']
            audit_repair.check_gate(dict(gate,idle=gate['wait']))
            require(gate['slots']>0 and r['job']==j and r['arm']==a,k)
            base,_ = audit_repair.check_run(dict(r['initial'],arm=a),j,a,p)
            price,token = base['objective'],base['final_id']
            clock = base['wall']
            counts = r['counts']
            require(counts['evaluated']==sum(counts.get(t,0) for t in audit_repair.TERMS) and
                    base['iterations']+counts['evaluated']<=cfg['iterations'] and
                    len(r['candidates'])<=spec['top'] and (not base['cutoff'] or r['cutoff']),k)
            for candidate in r['candidates']:
                v = candidate['result']
                value = measure(q,v,j,True)
                require(abs(value['objective']-candidate['cost'])<EPS and
                        candidate['cost']<=candidate['initial']+EPS and clock<=candidate['elapsed']<=r['wall'],k)
                clock = candidate['elapsed']
                if candidate['cost']<price-EPS:
                    price,token = candidate['cost'],identity(v,q)
            require(token==r['final_id'] and abs(price-r['cost'])<EPS and r['wall']>=clock
                    and (r['cutoff'] or clock<j['seconds']-repair_search.MARGIN),k)
            official = runs[k,a]
            yield dict(key=k,arm=a,joint=official['joint'],locked=official['sequential'],
                       official_gap=official['gap'],fresh_joint=base['objective'],
                       prefix_match=int(base['final_id']==read(route(root,a,j))['final_id']),
                       candidate_count=len(r['candidates']),cost=price,gap=price-official['sequential'],
                       result=outcome(price-official['sequential']),base_wall=base['wall'],wall=r['wall'],
                       evaluations=base['iterations']+counts['evaluated'],cutoff=int(r['cutoff']),
                       late=int(r['wall']>j['seconds']),final_id=token)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    run(parser.parse_args().root)
