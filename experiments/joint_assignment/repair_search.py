"""V9 development search. Keep an independently solved V8 incumbent on the same clock."""
from collections import Counter
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.state import route_distance
from models.routing.model_6.alns.warm_start import from_result
from . import acceptance_search, dispatch_v2, phase5, repair_pairs, route_search, van_dispatch
from .common import EPS, WASH
from .gap_search import Planner, exchanges
from .stable_seed import identity
from .strict_experiment import SECONDS, require
from .van_queue import repack
from .van_screen import collect, relevant, screened, shorten
from .wash_schedule import retime

DEPTH = 48
MARGIN = .6


def refine(p,base,start,stop):
    limit = phase5.ITERATIONS-base['info']['iterations']
    counts = Counter(evaluated=0)
    planner = Planner(p)
    menu = acceptance_search.bounded_menu(p)
    history,stages = [],[]
    visits,seen = {},set()
    fixed = p.assigned(base['assignment'])
    current,best,cost = fixed,base,base['info']['objective']

    def active():
        return perf_counter()<stop and counts['evaluated']<limit

    def offer(q,val,stage):
        nonlocal current,best,cost
        if not val or val['objective']>=cost-EPS:
            return False
        current,best,cost = q,val['result'],val['objective']
        history.append(dict(stage=stage,objective=cost,pool=val['pool'],
                            transport_cost=best['audit']['transport_cost'],seconds=perf_counter()-start))
        return True

    def record(name):
        previous = stages[-1]['objective'] if stages else base['info']['objective']
        snapshot = None
        if cost<previous-EPS:
            snapshot = dict({k:v for k,v in best.items() if k!='audit'},assignment=input_assignment(current))
        stages.append(dict(stage=name,objective=cost,elapsed=perf_counter()-start,evaluated=counts['evaluated'],
                           cutoff=not active(),snapshot=snapshot))

    def polish(q,val,kind,truck):
        offer(q,val,kind)
        if active():
            val = shorten(q,val['result'],stop,counts,limit) or val
            offer(q,val,kind+'_short')
        if truck and active():
            val = collect(q,val,stop,counts,limit,visits)
            offer(q,val,kind+'_return')
        winner = val
        for relax in (True,False):
            if not active():
                break
            move = repack(planner,q,val['result'],stop,counts,limit,True,12,relax)
            if move and move['objective']<winner['objective']-EPS:
                offer(q,move,kind+'_queue')
                winner = move
        return winner

    def scan(q,r,kind,construct):
        cache = {}
        variants = [from_result(q,r).routes['e2']]
        if construct:
            for fast,order in ((False,0),(True,0),(True,-1)):
                if active():
                    variants.append(route_search.make_vans(planner,q,menu,True,fast,stop,order))
        for vans in variants:
            if not vans or not active():
                continue
            token = tuple((v.base,v.vehicle,tuple(v.actions)) for v in vans)
            if token in seen:
                continue
            seen.add(token)
            counts['templates'] += 1
            charge = WASH*p.total+q.distance_cost['e2']*sum(route_distance(q,v) for v in vans)
            chosen = None
            for lower,state in screened(planner,q,vans,cache,stop,DEPTH,counts,limit):
                if chosen and lower+charge>=chosen['objective']-EPS:
                    continue
                val = retime(q,state,limit,stop,counts)
                if val and (not chosen or val['objective']<chosen['objective']-EPS):
                    chosen = val
            if chosen:
                polish(q,chosen,kind,False)

    def shortlist(stream,kind):
        selected,duplicates = {},set()
        for q,state in stream:
            if not active():
                break
            if not state:
                continue
            token = tuple((r.base,r.vehicle,tuple(r.actions)) for rows in state.routes.values() for r in rows)
            if token in duplicates:
                continue
            duplicates.add(token)
            key = tuple(o.satellite for o in q.orders)
            ranks = sorted(x[0] for x in selected.values())
            ceiling = ranks[2] if len(ranks)>=3 else None
            if key in selected:
                ceiling = min(ceiling or float('inf'),selected[key][0])
            val = relevant(q,state,ceiling,visits,counts,limit,stop)
            if val:
                selected[key] = val['objective'],q,val
        pool = []
        for _,q,val in sorted(selected.values(),key=lambda t:t[0])[:3]:
            if not active():
                break
            chosen = polish(q,val,kind,True)
            pool.append((chosen['objective'],q,chosen['result']))
        for n,(_,q,r) in enumerate(sorted(pool,key=lambda t:t[0])[:2]):
            if active():
                scan(q,r,kind+'_truck',n==0)

    scan(fixed,base,'rebuild',True)
    record('rebuild')
    if p.pool_max<p.total and active():
        shortlist(((q,s) for _,q,s in acceptance_search.candidates(p,stop)),'bands')
    record('bands')
    if active():
        shortlist(planner.candidates(stop),'layout')
    record('layout')
    for _ in range(6):
        if not active():
            break
        for q,state,cross in exchanges(planner,current,best,stop):
            if not active():
                break
            if offer(q,relevant(q,state,cost,visits,counts,limit,stop),'cross' if cross else 'swap'):
                break
        else:
            break
    if active():
        offer(current,repack(planner,current,best,stop,counts,limit,relax=True),'finish')
    record('exchange')
    if active():
        for q,state in repair_pairs.moves(planner,current,best,stop,counts,limit):
            if not active():
                break
            offer(q,relevant(q,state,cost,visits,counts,limit,stop),'partners')
    record('partners')
    stages[-1]['snapshot'] = None
    return current,best,history,stages,counts


def schedule(p):
    start = perf_counter()
    prefix = van_dispatch.schedule(p)
    base = prefix['result']
    stop = start+SECONDS-MARGIN
    q,solution,changes,stages,counts = refine(p,base,start,stop)
    info = dict(base['info'],method='repair_v9',incumbent_history=[*base['info']['incumbent_history'],*changes])
    result = dict(base,info=info)
    if changes:
        result = dispatch_v2._finalize(p,result,solution,input_assignment(q),counts,start)
        info['incumbent_history'].pop()
        result.pop('audit')
    else:
        info.update(iterations=info['iterations']+counts['evaluated'],dispatch=dict(counts),
                    evaluations=info['evaluations']+counts['evaluated'],runtime=perf_counter()-start)
    result.update(solver='repair_v9',solver_module=__name__)
    require(info['iterations']<=phase5.ITERATIONS and info['objective']<=base['info']['objective']+EPS,'V9 budget')
    phase5.check(p,result)
    token = identity(result,p)
    return dict(prefix=prefix,result=result,final_id=token,counts=dict(counts),stages=stages,
                cutoff=prefix['cutoff'] or stages[-1]['cutoff'],wall=perf_counter()-start)
