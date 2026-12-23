"""Exchange two single-box orders and repair the affected partner trips together."""
from itertools import combinations
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.state import Route, route_distance
from models.routing.model_6.alns.warm_start import from_result
from .common import EPS
from .van_queue import Queue, bounds


def partitions(ids):
    if not ids:
        yield ()
        return
    first,*others = ids
    for rest in partitions(others):
        yield ((first,),)+rest
    for i,other in enumerate(others):
        for rest in partitions(others[:i]+others[i+1:]):
            yield ((first,other),)+rest


def repair(planner,q,site,trips,x,y,ready,due,stop,counts):
    """Transfer y to x's two truck visits. Allow a neighbour to take the old partner."""
    queue = Queue(planner,q,site,{**ready,y:ready[x]},{**due,y:due[x]})
    loads = [tuple(o for o,k in r.actions if k=='d') for r in trips]
    i = next(i for i,ids in enumerate(loads) if x in ids)
    lengths = [route_distance(q,v) for v in trips]
    choices = []
    for j,other in enumerate(loads):
        if perf_counter()>=stop:
            return None
        ids = tuple(y if o==x else o for o in loads[i])+(other if j!=i else ())
        for blocks in partitions(ids):
            if len(blocks)>3:
                continue
            options = [queue.choices(block) for block in blocks]
            if not all(options):
                continue
            price = sum(t[0][0] for t in options)-lengths[i]-(lengths[j] if j!=i else 0.)
            choices.append((price,j,tuple(t[0] for t in options)))
    for price,j,add in sorted(choices)[:8]:
        if perf_counter()>=stop:
            return None
        remainder = queue.initial([v for k,v in enumerate(trips) if k not in (i,j)])
        if remainder is None:
            continue
        counts['placements'] += 1
        fleet = queue.insert(remainder,add) or queue.reorder(remainder,add)
        if fleet:
            vans = [Route('e2',site,v,list(t[1])) for v,row in enumerate(fleet) for t in row]
            return price,queue,vans


def moves(planner,q,result,stop,counts,limit):
    p = planner.p
    home = input_assignment(q)
    state = from_result(q,result)
    groups,work = {},[]
    for r in state.routes['e2']:
        groups.setdefault(r.base,[]).append(r)
        ids = tuple(o for o,k in r.actions if k=='d')
        for oid in ids:
            if p.order_map[oid].count==1:
                work.append((oid,r.base,ids,route_distance(q,r)))
    options = []
    for (x,s,a,da),(y,t,b,db) in combinations(work,2):
        if s==t:
            continue
        u = tuple(y if o==x else o for o in a)
        v = tuple(x if o==y else o for o in b)
        distance = planner.legs(s,u[0],u[-1])+planner.legs(t,v[0],v[-1])-da-db
        i,j = planner.customers[x],planner.customers[y]
        radial = planner.d(s,j)+planner.d(t,i)-planner.d(s,i)-planner.d(t,j)
        options.append((distance,radial,x,s,y,t))
    ready,due = bounds(q,result,True)
    # One ranking preserves existing pairs, the other ignores them.
    batch = sorted(options)[:20]+sorted(options,key=lambda v:v[1])[:20]
    for _,_,x,s,y,t in dict.fromkeys(batch):
        if perf_counter()>=stop or counts['evaluated']>=limit:
            return
        counts['evaluated'] += 1
        counts['partner_trials'] += 1
        left = repair(planner,q,s,groups[s],x,y,ready,due,stop,counts)
        if not left:
            continue
        right = repair(planner,q,t,groups[t],y,x,ready,due,stop,counts)
        if not right:
            continue
        if left[0]+right[0]>1.:
            continue
        swap = {x:y,y:x}
        trial = state.copy()
        for r in trial.routes['e1']:
            r.actions = [(swap.get(o,o),k) for o,k in r.actions]
        vans = [v for v in state.routes['e2'] if v.base not in (s,t)]
        for _,queue,trips in (left,right):
            vans.extend(queue.improve(trips,stop,counts,True,4))
        trial.routes['e2'] = vans
        mapping = dict(home)
        mapping[planner.customers[x]],mapping[planner.customers[y]] = t,s
        yield p.assigned(mapping),trial
