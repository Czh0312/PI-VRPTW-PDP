"""Counterfactuals after the benchmark. No diagnostic is available to either timed policy."""
from collections import Counter
from math import inf
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.state import Route, route_distance
from models.routing.model_6.alns.warm_start import from_result
from . import acceptance_search, audit_vans, locked_repair, route_search, van_dispatch
from .audit_routes import measure
from .common import EPS, WASH
from .gap_panel import problem, read, require, route
from .gap_search import Planner
from .run_repair import V8
from .van_queue import repack
from .van_screen import screened, shorten
from .wash_schedule import retime


def refine_fixed(j,p,base):
    q = p.assigned(base['assignment'])
    best,_,stages,_ = locked_repair.refine(q,base,0.,inf,100000)
    require(not stages[-1]['cutoff'],j['key'])
    row = measure(q,dict(best,assignment=base['assignment']),j,True)
    require(abs(row['objective']-stages[-1]['objective'])<EPS,j['key'])
    return row['objective']


class IncompleteProbe(Exception):
    pass


def available(counts,limit,stop):
    if counts['evaluated']>=limit or perf_counter()>=stop:
        raise IncompleteProbe


def templates(planner,q,menu,counts,limit,stop):
    """Rebuild the candidate scores before the V8 prefix chooses five maps."""
    seen,cache = set(),{}
    found = []
    for mode in ('within','daily','early','late'):
        pick = van_dispatch.pairing_menu(q,menu,mode)
        for fast,order in ((False,0),(True,-1),(True,0)):
            vans = route_search.make_vans(planner,q,pick,False,fast,stop,order)
            if not vans:
                continue
            token = tuple((r.vehicle,tuple(r.actions)) for r in vans)
            if token in seen:
                continue
            seen.add(token)
            actual = sum(route_distance(q,r) for r in vans)
            low = sum(planner.options(r.base,tuple(o for o,k in r.actions if k=='d'))[0][0] for r in vans)
            charge = actual*q.distance_cost['e2']+WASH*q.total
            best = None
            for price,trial in screened(planner,q,vans,cache,stop,van_dispatch.PATTERNS,counts,limit):
                if best and price+charge>=best['objective']-EPS:
                    continue
                val = retime(q,trial,limit,stop,counts)
                if val and (not best or val['objective']<best['objective']-EPS):
                    best = val
            if best:
                projected = best['objective']-(actual-low)*q.distance_cost['e2']
                found.append((projected,best['objective'],best,fast))
                if mode!='within' or q.pool_max==q.total or fast and order==-1:
                    break
    available(counts,limit,stop)
    return sorted(found,key=lambda t:t[:2])


def rank_maps(j,p,prefix,counts=None,limit=100000,stop=inf):
    """Only the geographical template stream. Restricted caps have additional constructors."""
    pl = Planner(p)
    menu = acceptance_search.bounded_menu(p)
    maps = list(route_search.alternatives(pl,stop))
    if p.pool_max<p.total:
        present = [input_assignment(q) for q in maps]
        maps.extend(q for q in list(pl.day_maps(stop))[:3] if input_assignment(q) not in present)
    items = []
    if counts is None:
        counts = Counter()
    for index,q in enumerate(maps,1):
        options = templates(pl,q,menu,counts,limit,stop)
        if options:
            items.append((options[0][:2],index,q,options))
    available(counts,limit,stop)
    require(len(maps)==prefix['counts']['maps'],j['key'])
    results = []
    for rank,(_,index,q,options) in enumerate(sorted(items,key=lambda t:t[0]),1):
        best = min((t[2] for t in options),key=lambda v:v['objective'])
        initial = best['objective']
        if rank<=van_dispatch.KEEP:
            for _,_,cur,fast in options[:van_dispatch.PAIR_KEEP]:
                if fast:
                    cur = shorten(q,cur['result'],stop,counts,limit) or cur
                for relax in (True,False):
                    val = repack(pl,q,cur['result'],stop,counts,limit,rounds=12,relax=relax)
                    if val and val['objective']<cur['objective']-EPS:
                        cur = val
                        break
                if cur['objective']<best['objective']-EPS:
                    best = cur
        assignment = input_assignment(q)
        r = dict(best['result'],assignment=assignment,info=dict(objective=best['objective']))
        require(abs(measure(q,r,j,True)['objective']-best['objective'])<EPS,j['key'])
        results.append(dict(index=index,rank=rank,assignment=assignment,initial=initial,queue=best['objective'],base=r))
    available(counts,limit,stop)
    if p.pool_max==p.total:
        for s,field in zip(prefix['stages'],('initial','queue')):
            require(abs(min(t[field] for t in results)-s['objective'])<EPS,j['key'])
    return [input_assignment(q) for q in maps],results


def ranked_queue(items):
    """Rank the five geographical candidates again after van scheduling."""
    return sorted((v for v in items if v['rank']<=van_dispatch.KEEP),key=lambda v:v['queue'])


def review(root,j,sj,payments):
    """Compare the same cap in both directions, including the non-losing direction.

    Use the V8 prefix of each run. Also rerun only the locked tail on the old
    paid V8 result. The four costs separate the two changes in either order.
    """
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    old_index = read(V8/'evidence/files.json')
    ranks,polished,layouts = {},{},{}
    for arm,paid in payments.items():
        old = audit_vans.historic(V8,old_index,route(V8,arm,sj))['result']
        joint = read(route(root,arm,j))
        sequential = read(route(root,arm,sj))
        prefix = joint['prefix']
        control = sequential['result']
        assignment = control['assignment']
        seed = paid['result']
        require(assignment==seed['assignment'],j['key'])
        x,y = joint['result']['info']['objective'],control['info']['objective']
        old8 = old['info']['objective']
        new8 = sequential['prefix']['result']['info']['objective']
        old9 = refine_fixed(j,p,old)
        require(abs(refine_fixed(j,p,sequential['prefix']['result'])-y)<EPS,j['key'])
        frozen = refine_fixed(j,p,prefix['result'])
        projected = None
        if seed['container_pool_size']<=j['cap']:
            fixed = p.assigned(assignment)
            checked = retime(fixed,from_result(fixed,seed),100000,inf,Counter())
            if checked:
                projected = checked['objective']
        token = prefix['final_id']
        if token not in ranks:
            ranks[token] = rank_maps(j,p,prefix)
        maps,items = ranks[token]
        target = next((t for t in items if t['assignment']==assignment),None)
        sites = sorted(set(assignment.values()))
        non_nearest = sum(s!=min(sites,key=lambda t:p.distance(t,c)) for c,s in assignment.items())
        detail = dict(key=j['key'],arm=arm,gap=x-y,joint=x,locked=y,
                      old_freight_v8=old8,new_freight_v8=new8,old_freight_v9=old9,new_freight_v9=y,
                      freight_at_v8=old8-new8,freight_at_v9=old9-y,
                      schedule_on_old=old8-old9,schedule_on_new=new8-y,
                      new_seed_projected=projected,changed_from_seed=audit_vans.changes(seed,control),
                      non_nearest=non_nearest,changed_vs_old=sum(assignment[c]!=s for c,s in old['assignment'].items()),
                      joint_prefix=prefix['result']['info']['objective'],frozen_joint_prefix=frozen,
                      initial_rank=maps.index(assignment)+1 if assignment in maps else None,
                      closest_map=min(sum(m[c]!=s for c,s in assignment.items()) for m in maps),
                      projected_rank=target['rank'] if target else None,template=target['initial'] if target else None,
                      after_queue=target['queue'] if target else None,after_fixed_repair=None,
                      joint_selected=int(prefix['result']['assignment']==assignment))
        # Rank using only the joint template stream. The paid map labels
        # candidates for interpretation after both repairs have been made.
        queue = ranked_queue(items)
        top = queue[:2]
        detail.update(queue_rank=next((i for i,t in enumerate(queue,1) if t is target),None),
                      best_queue=queue[0]['queue'] if queue else None,
                      frozen_joint_gap=frozen-y,
                      joint_kept_map=int(prefix['result']['assignment']==joint['result']['assignment']),
                      changed_customers='|'.join(c+' '+joint['result']['assignment'][c]+'->'+assignment[c]
                                                for c in sorted(assignment)
                                                if joint['result']['assignment'][c]!=assignment[c]))
        values = [x]
        for t in top:
            k = token,t['index']
            if k not in polished:
                polished[k] = refine_fixed(j,p,t['base'])
            values.append(polished[k])
        map_key = tuple(sorted(assignment.items()))
        if map_key not in layouts:
            layouts[map_key] = layout_check(p,assignment)
        detail.update(layouts[map_key],top_two_cost=min(values),top_two_gap=min(values)-y,
                      top_two_contains_target=int(any(t['assignment']==assignment for t in top)))
        if target:
            k = token,target['index']
            if k not in polished:
                polished[k] = refine_fixed(j,p,target['base'])
            detail['after_fixed_repair'] = polished[k]
        yield detail


def layout_check(p,home):
    """Which fixed map survived generation in the independent-window stream?"""
    from .van_screen import relevant
    from .locked_repair import LockedPlanner
    target = tuple(home[o.customer] for o in p.orders)
    stats = {}
    for label,pl in [('joint',Planner(p)),('locked',LockedPlanner(p.assigned(home)))]:
        streams = [('layout',pl.candidates(inf))]
        if p.pool_max<p.total:
            streams.append(('bands',((q,state) for _,q,state in acceptance_search.candidates(pl.p,inf))))
        for name,stream in streams:
            counts,visits,seen,ranks = Counter(),{},set(),{}
            for fixed,state in stream:
                if not state:
                    continue
                candidate = tuple(o.satellite for o in fixed.orders)
                seen.add(candidate)
                val = relevant(fixed,state,ranks.get(candidate),visits,counts,100000,inf)
                if val:
                    ranks[candidate] = val['objective']
            require(counts['evaluated']<100000,'Layout diagnostic')
            tag = label+'_'+name
            stats[tag+'_maps'] = len(seen)
            stats[tag+'_built_target'] = int(target in seen)
            stats[tag+'_cost'] = ranks.get(target)
            stats[tag+'_rank'] = sorted(ranks,key=ranks.get).index(target)+1 if target in ranks else None
    return stats


def routes_changed(j,arm,joint,fixed):
    """Actual customers and visit sequences at each differing trip in a losing pair."""
    p = problem(j)
    a,b = (audit_vans.partners(r) for r in (joint,fixed))
    changed = {o.id for o in p.orders if a[o.id]!=b[o.id] or
               joint['assignment'][o.customer]!=fixed['assignment'][o.customer]}
    for method,r in [('joint',joint),('sequential',fixed)]:
        for trip in r['e2_trips']:
            events = trip['events']
            ids = [e['order_id'] for e in events if e['kind']=='d']
            if changed and not changed.intersection(ids):
                continue
            van = Route('e2',trip['satellite_id'],trip['vehicle_id'],
                        [(e['order_id'],e['kind']) for e in events])
            yield dict(key=j['key'],arm=arm,policy=method,site=trip['satellite_id'],vehicle=trip['vehicle_id'],
                       departure=trip['departure'],returned=trip['return_complete'],boxes=p.boxes(ids),
                       orders='|'.join(p.order_map[i].customer for i in ids),
                       visits='|'.join(p.order_map[e['order_id']].customer+e['kind'] for e in events),
                       km=route_distance(p,van))
