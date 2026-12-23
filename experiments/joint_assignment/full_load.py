"""Full-stock diagnostic. One E1 tour can supply vans from several time windows."""
from collections import Counter, defaultdict
from itertools import combinations
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.release import _jobs
from . import acceptance_search, dispatch_v2, gap_search, phase5
from .common import EPS
from .gap_search import Planner, exchanges, retime
from .stable_seed import identity
from .strict_experiment import SECONDS, require

KEEP = 12
REFINE = 4


def layouts(planner,stop):
    """Rank daily sets by one round trip and actual pair mileage, before deciding
    how to group the van orders. The optimistic costs never count as solutions.
    """
    p = planner.p
    seen,plans = set(),[]
    menu = acceptance_search.bounded_menu(p)
    for n in (2,3,4):
        for sites in combinations(planner.sites,n):
            if perf_counter()>=stop:
                return
            mapping = tuple(min(sites,key=lambda s:planner.d(s,o.customer)) for o in p.orders)
            if mapping in seen:
                continue
            seen.add(mapping)
            groups = defaultdict(list)
            for o,s in zip(p.orders,mapping):
                groups[s].append(o)
            length,order = planner.tour(tuple(sorted(groups)))
            distance = sum(planner.legs(s,t[0],t[-1]) for s,orders in groups.items() for t in _jobs(p,s,orders))
            price = length*p.distance_cost['e1']+distance*p.distance_cost['e2']
            plans.append((price,order,groups))
    # Within-window pairing avoids blocking a van until a much later delivery.
    for price,order,groups in sorted(plans,key=lambda v:v[0])[:KEEP]:
        for within in (True,False):
            stops = []
            for site in order:
                if perf_counter()>=stop:
                    return
                blocks = defaultdict(list)
                for o in groups[site]:
                    blocks[o.delivery_window[0] if within else 0].append(o.id)
                jobs = tuple(pair for ids in blocks.values() for pair in menu(site,tuple(ids))[1])
                stops.append((site,jobs))
            for mode in ('short','fast'):
                if perf_counter()>=stop:
                    return
                trial = planner.build([(price,stops)],mode)
                if trial:
                    yield trial,within


def refine(p,base,start,stop):
    limit = phase5.ITERATIONS-base['info']['iterations']
    counts = Counter()
    planner = Planner(p)
    history = []
    pool = {}
    current = p.assigned(base['assignment'])
    best,cost = base,base['info']['objective']

    def offer(q,val,stage):
        nonlocal current,best,cost
        r = val['result']
        objective = r['audit']['objective']
        if objective < cost-EPS:
            current,best,cost = q,r,objective
            history.append(dict(stage=stage,objective=cost,seconds=perf_counter()-start,
                                pool=r['container_pool_size'],transport_cost=r['audit']['transport_cost']))

    for (q,state),within in layouts(planner,stop):
        if counts['evaluated']>=limit or perf_counter()>=stop:
            break
        counts['tried'] += 1
        value = retime(q,state,limit,stop,counts)
        if value:
            counts['valid'] += 1
            offer(q,value,'window' if within else 'day')
            key = tuple(o.satellite for o in q.orders)
            if key not in pool or value['objective']<pool[key][0]-EPS:
                pool[key] = value['objective'],q,value['result']
    counts['valid_maps'] = len(pool)
    for _,q,r in sorted(pool.values(),key=lambda item:item[0])[:REFINE]:
        if perf_counter()>=stop or counts['evaluated']>=limit:
            break
        value = acceptance_search.van_search(q,r,stop,counts,limit)
        if value:
            offer(q,value,'polish')
    if history:
        for _ in range(8):
            if perf_counter()>=stop or counts['evaluated']>=limit:
                break
            for q,state,cross in exchanges(planner,current,best,stop):
                value = retime(q,state,limit,stop,counts)
                if value and value['objective'] < cost-EPS:
                    offer(q,value,'cross' if cross else 'swap')
                    break
            else:
                break
    return best,current,history,counts


def schedule(p):
    require(p.pool_max==p.total,'Full stock only')
    start = perf_counter()
    prefix = gap_search.schedule(p)
    base = prefix['result']
    require(base['feasible'],'Missing V6 prefix')
    stop = start+SECONDS-gap_search.MARGIN
    best,q,history,counts = refine(p,base,start,stop)
    cutoff = perf_counter()>=stop
    info = dict(base['info'],incumbent_history=[*base['info']['incumbent_history'],*history])
    result = dict(base,info=info)
    if history:
        result = dispatch_v2._finalize(p,result,best,input_assignment(q),counts,start)
        info['incumbent_history'].pop()
        result.pop('audit',None)
    else:
        info.update(iterations=info['iterations']+counts['evaluated'],
                    evaluations=info['evaluations']+counts['evaluated'],dispatch=dict(counts),
                    runtime=perf_counter()-start)
    result['solver_module'] = __name__
    wall = perf_counter()-start
    require(info['iterations']<=phase5.ITERATIONS and info['objective']<=base['info']['objective']+EPS,'Full tour')
    phase5.check(p,result)
    return dict(prefix=prefix,result=result,wall=wall,cutoff=cutoff,counts=dict(counts),
                history=history,final_id=identity(result,p))
