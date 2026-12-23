"""Re-pair deliveries and reschedule van queues inside the truck handoff windows."""
from collections import defaultdict
from itertools import combinations, product
from time import perf_counter

from models.routing.model_6.alns.state import Route
from models.routing.model_6.alns.warm_start import from_result
from .common import EPS
from .wash_schedule import retime


def bounds(p,result,relax=False):
    ready,due = {},{}
    for trip in result['e1_trips']:
        for e in trip['events']:
            if e['kind']=='d':
                ready.update(dict.fromkeys(e['order_ids'],e['start']+p.service(e['site_id'])))
            else:
                due.update(dict.fromkeys(e['order_ids'],e['start']))
    if relax:
        # Test waiting on each truck's final return leg. A wash may still be
        # required by the other truck. Only a fresh stock replay can accept it.
        day = p.operating_policy
        last = {}
        for t in sorted(result['e1_trips'],key=lambda t:t['departure']):
            last[t['vehicle_id']] = t
        for trip in last.values():
            node = p.depot
            end = min(day.vehicle_deadline-day.e1_turnaround_time,
                      day.cycle_end-day.cleaning_duration)-day.depot_return_unload_time
            for e in reversed(trip['events']):
                if e['kind']!='p':
                    break
                site = e['site_id']
                end -= p.service(site)+p.travel(site,node)
                due.update(dict.fromkeys(e['order_ids'],end))
                node = site
    return ready,due


def envelope(p,site,seq,ready,due):
    """For a fixed visit order return (latest start, duration, earliest finish).

    Starting at t <= latest, unloading ends at max(t+duration, earliest).
    Propagate both terms through each delivery, use time and pickup.
    """
    day = p.operating_policy
    lag = day.e2_dispatch_prep_time
    floor = ready+lag
    last = site
    latest = day.vehicle_deadline
    pickups = {}
    for oid,kind in seq:
        order = p.order_map[oid]
        travel = p.travel(last,order.customer)
        last = order.customer
        low,high = order.delivery_window if kind=='d' else order.pickup_window
        lag += travel
        floor = max(low,floor+travel)
        if kind=='p':
            a,b = pickups[oid]
            lag,floor = max(lag,a),max(floor,b)
        if floor>high:
            return None
        latest = min(latest,high-lag)
        lag += order.service_time
        floor += order.service_time
        if kind=='d':
            pickups[oid] = lag+order.min_use_time,floor+order.min_use_time
    turn = day.e2_turnaround_time
    tail = p.travel(last,site)+day.e2_return_unload_time
    lag += tail
    floor += tail
    end = min(due,day.vehicle_deadline-turn)
    latest = min(latest,end-lag)
    if latest<ready or floor>end:
        return None
    return latest,lag+turn,floor+turn


class Queue:
    """A van queue is ordered by trip, not by original vehicle departure time."""
    def __init__(self,planner,q,site,ready,due):
        self.planner,self.p,self.site = planner,q,site
        self.ready,self.due = ready,due
        self.day = q.operating_policy
        self.cache = {}

    def choices(self,ids):
        ids = tuple(sorted(ids))
        if ids not in self.cache:
            start = max(self.ready[o] for o in ids)
            stop = min(self.due[o] for o in ids)
            options = []
            if start<stop and self.p.boxes(ids)<=2:
                for km,seq in self.planner.options(self.site,ids):
                    limits = envelope(self.p,self.site,seq,start,stop)
                    if limits:
                        options.append((km,seq,*limits))
            self.cache[ids] = options
        return self.cache[ids]

    def initial(self,trips):
        fleet = [[] for _ in range(self.p.fleet.e2_per_sat_count)]
        for r in trips:
            ids = tuple(o for o,k in r.actions if k=='d')
            if not 1<=len(ids)<=2 or sorted(ids)!=sorted(o for o,k in r.actions if k=='p'):
                return None
            option = next((v for v in self.choices(ids) if v[1]==tuple(r.actions)),None)
            if option is None:
                return None
            fleet[r.vehicle].append(option)
        return tuple(tuple(q) for q in fleet)

    def slots(self,fleet):
        """Propagate the next trip's latest permissible start backwards."""
        for v,queue in enumerate(fleet):
            if len(queue)>=self.day.e2_max_trips_per_vehicle:
                continue
            latest = [self.day.vehicle_deadline]
            for _,_,end,duration,_ in reversed(queue):
                latest.append(min(end,latest[-1]-duration))
            start = self.day.cycle_start
            for i,end in enumerate(reversed(latest)):
                yield v,i,start,end
                if i<len(queue):
                    _,_,_,duration,floor = queue[i]
                    start = max(start+duration,floor)

    def insert(self,fleet,loads):
        """Place replacements in any truck-compatible gaps, including another van."""
        if not loads:
            return fleet
        _,_,hi,duration,floor = loads[0]
        options = []
        for v,i,start,end in self.slots(fleet):
            finish = max(floor,start+duration)
            if start<=hi and finish<=end:
                options.append((end-finish,finish,v,i))
        for _,_,v,i in sorted(options):
            q = fleet[v]
            changed = fleet[:v]+(q[:i]+loads[:1]+q[i:],)+fleet[v+1:]
            value = self.insert(changed,loads[1:])
            if value is not None:
                return value
        return None

    def alternatives(self,fleet,allow_pairs):
        jobs = [(v,i,t,tuple(o for o,k in t[1] if k=='d')) for v,row in enumerate(fleet)
                for i,t in enumerate(row)]
        moves = []
        for v,i,t,ids in jobs:
            for opt in self.choices(ids):
                if opt[0]<t[0]-EPS:
                    moves.append((opt[0]-t[0],((v,i),),(opt,)))
        for (v,i,a,x),(w,j,b,y) in combinations(jobs,2):
            old = a[0]+b[0]
            ids = tuple(sorted(x+y))
            divisions = []
            if not allow_pairs:
                divisions.append((x,y))
            else:
                if len(ids)==2:
                    divisions.append((ids,))
                for size in (1,2):
                    for left in combinations(ids[1:],size-1):
                        rest = tuple(k for k in ids[1:] if k not in left)
                        if 1<=len(rest)<=2:
                            divisions.append(((ids[0],)+left,rest))
            for blocks in divisions:
                options = [self.choices(block) for block in blocks]
                if not all(options) or sum(t[0][0] for t in options)>=old-EPS:
                    continue
                for item in product(*options):
                    gain = sum(t[0] for t in item)-old
                    if gain < -EPS:
                        moves.append((gain,((v,i),(w,j)),item))
        return sorted(moves)

    def reorder(self,fleet,loads):
        """Reschedule untouched jobs too when no two isolated gaps suffice."""
        work = [*loads,*(t for row in fleet for t in row)]
        for key in (lambda t:t[2],lambda t:t[4]-t[3],lambda t:t[4]):
            queues = [[] for _ in fleet]
            times = [self.day.cycle_start]*len(fleet)
            for item in sorted(work,key=key):
                _,_,hi,duration,floor = item
                v = min((v for v,t in enumerate(times) if t<=hi and
                         len(queues[v])<self.day.e2_max_trips_per_vehicle),
                        key=times.__getitem__,default=None)
                if v is None:
                    break
                queues[v].append(item)
                times[v] = max(floor,times[v]+duration)
            else:
                return tuple(tuple(q) for q in queues)
        return None

    def improve(self,trips,stop,counts,allow_pairs,rounds):
        fleet = self.initial(trips)
        if not fleet:
            return trips
        changed = False
        for _ in range(rounds):
            if perf_counter()>=stop:
                break
            for rank,(_,removed,loads) in enumerate(self.alternatives(fleet,allow_pairs)[:64]):
                if perf_counter()>=stop:
                    break
                counts['placements'] += 1
                remainder = tuple(tuple(t for i,t in enumerate(row) if (v,i) not in removed)
                                  for v,row in enumerate(fleet))
                value = self.insert(remainder,loads)
                if not value and rank<12:
                    value = self.reorder(remainder,loads)
                if value:
                    fleet = value
                    counts['queue_moves'] += 1
                    changed = True
                    break
            else:
                break
        if not changed:
            return trips
        return [Route('e2',self.site,v,list(t[1])) for v,row in enumerate(fleet) for t in row]


def repack(planner,q,result,stop,counts,limit,allow_pairs=True,rounds=8,relax=False):
    """Freeze the truck visits for local placement, then replay the full system."""
    state = from_result(q,result)
    ready,due = bounds(q,result,relax)
    by_site = defaultdict(list)
    for r in state.routes['e2']:
        by_site[r.base].append(r)
    work = []
    before = counts['queue_moves']
    for site,trips in sorted(by_site.items()):
        if perf_counter()>=stop or counts['evaluated']>=limit:
            return None
        work.extend(Queue(planner,q,site,ready,due).improve(trips,stop,counts,allow_pairs,rounds))
    if counts['queue_moves']==before:
        return None
    state.routes['e2'] = work
    return retime(q,state,limit,stop,counts)
