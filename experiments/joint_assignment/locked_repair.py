"""The scheduling neighbourhood of the sealed V9 search on one paid assignment.

The original release is content-addressed. Reuse its generators and decoder,
restricting window layouts to the input sites and dropping all cross-site moves.
"""
from collections import Counter, defaultdict
from itertools import combinations
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.state import route_distance
from models.routing.model_6.alns.warm_start import from_result
from . import acceptance_search, dispatch_v2, phase5, route_search, van_dispatch
from .common import EPS, WASH
from .gap_search import Planner, exchanges
from .repair_search import DEPTH, MARGIN
from .stable_seed import identity
from .strict_experiment import SECONDS, require
from .van_queue import repack
from .van_screen import collect, relevant, screened, shorten
from .wash_schedule import retime


class LockedPlanner(Planner):
    """Use Planner's savings pairs and time partitions with fixed ownership."""

    def menu(self,ids,stop):
        p = self.p
        home = {i:p.order_map[i].satellite for i in ids}
        singles = [i for i in ids if p.order_map[i].count==1]
        prices = []
        for a,b in combinations(singles,2):
            if perf_counter()>=stop:
                return []
            s = home[a]
            if s!=home[b] or p.task(a,'d')[1]+p.task(b,'d')[1]>p.fleet.e2_weight_cap+EPS or (
                    2*p.fleet.container_volume>p.fleet.e2_volume_cap+EPS):
                continue
            length = self.legs(s,a,b)
            saving = self.legs(s,a,a)+self.legs(s,b,b)-length
            if saving>EPS:
                prices.append((-saving,a,b,s,length))
        unused = set(ids)
        loads = defaultdict(list)
        km = 0.
        for _,a,b,s,length in sorted(prices):
            if a in unused and b in unused:
                unused.difference_update((a,b))
                loads[s].append((a,b))
                km += length
        for a in sorted(unused):
            loads[home[a]].append((a,))
            km += self.legs(home[a],a,a)
        truck,path = self.tour(tuple(sorted(loads)))
        stops = tuple((s,tuple(loads[s])) for s in path)
        return [(p.distance_cost['e1']*truck+p.distance_cost['e2']*km,stops)]


def refine(q,base,start,stop,limit):
    home = input_assignment(q)
    require(not q.free_assignment and base['assignment']==home,'Expected locked V8 schedule')
    planner = LockedPlanner(q)
    menu = acceptance_search.bounded_menu(q)
    counts = Counter(evaluated=0)
    stages,history = [],[]
    visits,seen = {},set()
    best,cost = base,base['info']['objective']

    def active():
        return perf_counter()<stop and counts['evaluated']<limit

    def offer(val,stage):
        nonlocal best,cost
        if not val or val['objective']>=cost-EPS:
            return False
        best,cost = val['result'],val['objective']
        history.append(dict(stage=stage,objective=cost,pool=val['pool'],
                            transport_cost=best['audit']['transport_cost'],seconds=perf_counter()-start))
        return True

    def record(name):
        previous = stages[-1]['objective'] if stages else base['info']['objective']
        snapshot = None
        if cost<previous-EPS and name!='exchange':
            snapshot = dict({k:v for k,v in best.items() if k!='audit'},assignment=home)
        stages.append(dict(stage=name,objective=cost,elapsed=perf_counter()-start,evaluated=counts['evaluated'],
                           cutoff=not active(),snapshot=snapshot))

    def polish(val,kind,truck):
        offer(val,kind)
        if active():
            val = shorten(q,val['result'],stop,counts,limit) or val
            offer(val,kind+'_short')
        if truck and active():
            val = collect(q,val,stop,counts,limit,visits)
            offer(val,kind+'_return')
        winner = val
        for relax in (True,False):
            if not active():
                break
            move = repack(planner,q,val['result'],stop,counts,limit,True,12,relax)
            if move and move['objective']<winner['objective']-EPS:
                offer(move,kind+'_queue')
                winner = move
        return winner

    def scan(r,kind):
        cache = {}
        variants = [from_result(q,r).routes['e2']]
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
            charge = WASH*q.total+q.distance_cost['e2']*sum(route_distance(q,v) for v in vans)
            chosen = None
            for lower,state in screened(planner,q,vans,cache,stop,DEPTH,counts,limit):
                if chosen and lower+charge>=chosen['objective']-EPS:
                    continue
                val = retime(q,state,limit,stop,counts)
                if val and (not chosen or val['objective']<chosen['objective']-EPS):
                    chosen = val
            if chosen:
                polish(chosen,kind,False)

    def shortlist(stream,kind):
        # V9 keeps one schedule per assignment. Here the list has a single key.
        chosen,duplicates = None,set()
        for fixed,state in stream:
            if not active():
                break
            if not state:
                continue
            require(input_assignment(fixed)==home,kind)
            token = tuple((r.base,r.vehicle,tuple(r.actions)) for rows in state.routes.values() for r in rows)
            if token in duplicates:
                continue
            duplicates.add(token)
            ceiling = chosen['objective'] if chosen else None
            val = relevant(q,state,ceiling,visits,counts,limit,stop)
            if val:
                chosen = val
        if chosen and active():
            polished = polish(chosen,kind,True)
            if active():
                scan(polished['result'],kind+'_truck')

    scan(base,'rebuild')
    record('rebuild')
    if q.pool_max<q.total and active():
        shortlist(((fixed,s) for _,fixed,s in acceptance_search.candidates(q,stop)),'bands')
    record('bands')
    if active():
        shortlist(planner.candidates(stop),'layout')
    record('layout')
    for _ in range(6):
        if not active():
            break
        for fixed,state,cross in exchanges(planner,q,best,stop):
            if not active():
                break
            if cross:
                continue
            require(input_assignment(fixed)==home,'Changed swap')
            if offer(relevant(q,state,cost,visits,counts,limit,stop),'swap'):
                break
        else:
            break
    if active():
        offer(repack(planner,q,best,stop,counts,limit,relax=True),'finish')
    record('exchange')
    return best,history,stages,counts


def schedule(p,first):
    start = perf_counter()-first['wall']
    prefix = van_dispatch.schedule(p,first)
    base = prefix['result']
    paid = first['result']
    q = p.assigned(paid['assignment'])
    used = max(paid['info']['evaluations'],paid['info']['iterations'])+prefix['counts']['evaluated']
    solution,changes,stages,counts = refine(q,base,start,start+SECONDS-MARGIN,phase5.ITERATIONS-used)
    info = dict(base['info'],method='locked_repair_v9',incumbent_history=[*base['info']['incumbent_history'],*changes])
    result = dict(base,info=info)
    if changes:
        result = dispatch_v2._finalize(q,result,solution,input_assignment(q),counts,start)
        info['incumbent_history'].pop()
        result.pop('audit')
    else:
        info.update(iterations=info['iterations']+counts['evaluated'],dispatch=dict(counts),runtime=perf_counter()-start)
    info['evaluations'] = paid['info']['evaluations']+prefix['counts']['evaluated']+counts['evaluated']
    result.update(solver='locked_repair_v9',solver_module=__name__)
    require(max(info['iterations'],info['evaluations'])<=phase5.ITERATIONS and
            result['assignment']==paid['assignment'] and info['objective']<=base['info']['objective']+EPS,'Locked V9')
    phase5.check(q,result)
    token = identity(result,q)
    return dict(prefix=prefix,result=result,final_id=token,counts=dict(counts),stages=stages,
                cutoff=prefix['cutoff'] or stages[-1]['cutoff'],wall=perf_counter()-start)
