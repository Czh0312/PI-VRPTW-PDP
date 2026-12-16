"""Strict M6 candidate with deterministic band coverage and a shared end-to-end clock."""
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import combinations, permutations, product
from heapq import nsmallest
from hashlib import sha256
import json
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.alns.release import _jobs
from . import balanced_reuse, dispatch_v2 as old, phase5
from .common import EPS
from .dispatch_v3 import RESERVE, END_MARGIN, TRUCK_TIME, SEED_TIME
from .return_waves import build, coordinate
from .wash_schedule import retime
from .strict_experiment import SECONDS, SEED, require

# Same 10 layouts per band and at most 32 ranked combinations as V3b.
# An explicit trial list replaces sampling a variable prefix of 96 trials.
MAX_LAYOUTS = 10
MAX_SCANS = 1024
MAX_PAIRS = 32
MODES = (('distance',False),('distance',True),('fast',False))
TRIALS = (16,8,8)


def signature(obj):
    return sha256(json.dumps(obj, sort_keys=True, separators=(',',':')).encode()).hexdigest()


def identity(warm, q):
    if warm is None:
        return None
    return signature([warm.get('assignment',input_assignment(q)),warm['e1_trips'],warm['e2_trips']])


def rankings(q, band):
    """Visit the same single-site, two-site cut and nearest triple layouts as V3b.

    Skip obviously overweight blocks. Compute the cheapest partition of whole
    stops between the two trucks before doing expensive van pairing.
    """
    orders = sorted(band,key=lambda o:o.id)
    f, depot, dist = q.fleet, q.depot, q.distance
    sites = sorted(q.satellites)
    ids = tuple(o.id for o in orders)
    n = len(ids)
    weight = {o.id:o.count*f.container_weight+o.goods_weight for o in orders}
    units = {o.id:o.count for o in orders}
    distances = {s:tuple(dist(s,o.customer) for o in orders) for s in sites}
    capacity = int((f.e1_volume_cap+EPS)/f.container_volume)

    def proposals():
        yield tuple(o.satellite for o in orders)
        if not q.free_assignment:
            return
        if n<=capacity:
            for s in sites:
                yield (s,)*n
        for s,t in combinations(sites,2):
            extra = tuple(a-b for a,b in zip(distances[s],distances[t]))
            indices = sorted(range(n),key=extra.__getitem__)
            # Each customer needs at least one physical box.
            for cut in range(max(1,n-capacity),min(n-1,capacity)+1):
                placement = [t]*n
                for i in indices[:cut]:
                    placement[i] = s
                yield tuple(placement)
        for triple in combinations(sites,3):
            yield tuple(min(triple,key=lambda s:(distances[s][i],s)) for i in range(n))

    @lru_cache(None)
    def route(sites):
        def distance(order):
            return sum(dist(a,b)+dist(b,a) for a,b in zip((depot,)+order,order))
        return min((distance(order),order) for order in permutations(sites))

    def feasible(w,b):
        return b<=capacity and w<=f.e1_weight_cap+EPS

    visited = set()
    for proposal in proposals():
        if proposal in visited:
            continue
        visited.add(proposal)
        groups = defaultdict(list)
        for site,oid in zip(proposal,ids):
            groups[site].append(oid)
        keys = tuple(sorted(groups))
        if len(keys)>4:
            continue
        size = {s:(sum(weight[i] for i in g),sum(units[i] for i in g)) for s,g in groups.items()}
        if not all(feasible(*v) for v in size.values()):
            continue
        partitions = [(keys,)]
        if f.e1_count>=2:
            for count in range(len(keys)-1):
                for more in combinations(keys[1:],count):
                    left = (keys[0],)+more
                    partitions.append((left,tuple(k for k in keys if k not in left)))
        best = None
        for parts in partitions:
            if any(len(g)>1 and not feasible(sum(size[s][0] for s in g),sum(size[s][1] for s in g))
                   for g in parts):
                continue
            legs = [route(g) for g in parts]
            km = sum(d for d,_ in legs)
            tours = tuple(tuple((s,tuple(groups[s])) for s in order) for _,order in legs)
            if best is None or (km,tours)<best:
                best = (km,tours)
        if best:
            # Cheap geometric ranking only. The full cost is always re-evaluated.
            proxy = sum(distances[s][i] for i,s in enumerate(proposal))
            yield q.distance_cost['e1']*best[0]+q.distance_cost['e2']*proxy, best


def screen(q, bands, stop, log):
    """Rank inexpensive layouts for every band, then refine in round-robin order."""
    if perf_counter()>=stop:
        return []
    menus = []
    for band in bands:
        ranked = []
        for candidate in rankings(q,band):
            if perf_counter()>=stop:
                log['timeout'] = 'layouts'
                return []
            ranked.append(candidate)
            if len(ranked)>=MAX_SCANS:
                break
        menus.append(sorted(ranked))
    # Cost of a feasible van pairing for each whole stop, without duplication.
    @lru_cache(None)
    def radial(s, ids):
        jobs = _jobs(q,s,[q.order_map[oid] for oid in ids])
        if len(jobs)>q.fleet.e2_per_sat_count*q.operating_policy.e2_max_trips_per_vehicle:
            return float('inf')
        def distance(job):
            a,b = (q.order_map[oid].customer for oid in (job[0],job[-1]))
            return q.distance(s,a)+q.distance(a,b)+q.distance(b,s)
        return sum(map(distance,jobs))

    output = [[] for _ in menus]
    goals = [min(len(m),48) for m in menus]
    log.update(available=list(map(len,menus)),target=goals,screened=[0]*len(goals))
    for index in range(max(goals,default=0)):
        for b,menu in enumerate(menus):
            if index>=goals[b]:
                continue
            if perf_counter()>=stop:
                log['timeout'] = 'ranking'
                return []
            _,(km,stops) = menu[index]
            local = sum(radial(s,ids) for group in stops for s,ids in group)
            log['screened'][b] += 1
            if local<float('inf'):
                cost = q.distance_cost['e1']*km+q.distance_cost['e2']*local
                output[b].append((cost,stops))
    return [sorted(items)[:MAX_LAYOUTS] for items in output]


def construct(q,prior,stop,counts,limit,log):
    """Screen the same quota in every run and interleave all three construction modes."""
    best,cost = prior,float('inf')
    if prior is not None:
        cost = audit_solution(q,prior)['objective']
    ledger = defaultdict(list)
    for o in q.orders:
        ledger[o.release_time or 0,o.delivery_window[0]].append(o)
    require(2<=len(ledger)<=4 and len(q.satellites)<=10,'Unexpected tight panel')
    log.update(bands=len(ledger),attempts=[0,0,0],planned=[0,0,0],timeout='')
    menus = screen(q,[ledger[k] for k in sorted(ledger)],stop,log)
    log['layout_id'] = signature(menus)
    if not menus or not all(menus):
        log['fallback'] = 'empty_layout'
        return best
    plans = nsmallest(MAX_PAIRS,product(*menus),key=lambda plan:sum(row[0] for row in plan))
    log['planned'] = [min(n,len(plans)) for n in TRIALS]
    fixed_map = input_assignment(q)
    for index,plan in enumerate(plans[:max(TRIALS)]):
        bands = [routes for _,routes in plan]
        mapping = {}
        for band in bands:
            for group in band:
                for site,ids in group:
                    for oid in ids:
                        customer = q.order_map[oid].customer
                        if mapping.setdefault(customer,site)!=site:
                            mapping[customer] = None
        if None in mapping.values():
            continue
        require(q.free_assignment or mapping==fixed_map,'Paid assignment changed')
        fixed = q.assigned(mapping) if q.free_assignment else q
        for k,(mode,flip) in enumerate(MODES):
            if index>=TRIALS[k]:
                continue
            if perf_counter()>=stop or counts['evaluated']>=limit:
                log['timeout'] = 'trials'
                return best
            st = build(fixed,bands,mode,flip)
            counts['wave_plans'] += 1
            log['attempts'][k] += 1
            if not st:
                continue
            value = retime(fixed,st,limit,stop,counts)
            if perf_counter()>=stop:
                log['timeout'] = 'decode'
            if value and value['objective'] < cost-EPS:
                cost = value['objective']
                best = dict(value['result'],assignment=mapping)
                counts['seed_accepted'] += 1
    return best


def schedule(p, policy, first, method):
    """Instrument both methods at the same boundaries, after the solver clock stops."""
    require(method in ('v3b','v4'),'Unknown constructor')
    constructor = balanced_reuse.construct if method=='v3b' else construct
    evidence = {}
    params = () if method=='v3b' else (evidence,)
    require(p.order_count==50 and p.free_assignment and not p.restricted_trip_domain and
            p.objective_mode=='total_cost' and policy in ('sequential','joint') and
            (policy=='sequential') == (first is not None), 'Policy contract')
    start,cpu = perf_counter(), process_time()
    charge = first['wall'] if first else 0.
    prior = first['result'] if first else None
    limit = phase5.ITERATIONS-(prior['info']['iterations'] if prior else 0)
    deadline = start+SECONDS-charge
    stats = Counter()
    warm = source = None
    locked = 0
    q = p
    if prior:
        q = p.assigned(prior['assignment'])
        warm,source,locked = old.locked_seed(q,prior,start+.22*(SECONDS-charge),limit,stats)
    seed_start = perf_counter()
    trial = constructor(q,warm,min(deadline-RESERVE-.2,seed_start+SEED_TIME),stats,limit,*params)
    if trial is not warm:
        warm,source = trial,'coordinated'
    seed_wall = perf_counter()-seed_start
    search = deadline-RESERVE-perf_counter()
    require(search>0 and limit>stats['evaluated'],'No ALNS time')
    result = solve_alns(q,seed=SEED,max_time=search,max_iterations=limit-stats['evaluated'],
                        initial_result=warm)
    if prior:
        result['assignment'] = prior['assignment']
    refine = perf_counter()
    remaining = limit-result['info']['iterations']
    cutoff = deadline-END_MARGIN-TRUCK_TIME
    result = old.improve(q,result,cutoff,remaining,start,stats)
    info = result['info']
    if 'dispatch' not in info:
        info['iterations'] += stats['evaluated']
        info['evaluations'] += stats['evaluated']
    prior_count = stats['evaluated']
    before = info.get('objective')
    tick = perf_counter()
    if result['feasible'] and tick < deadline-END_MARGIN:
        mapping = result['assignment']
        fixed = q.assigned(mapping) if q.free_assignment else q
        winner = coordinate(fixed,result,deadline-END_MARGIN,stats,remaining,True)
        if winner is not None:
            result = old._finalize(q,result,winner,mapping,Counter(),start)
    additional = stats['evaluated']-prior_count
    info.update(dispatch=dict(stats), iterations=info['iterations']+additional,
                evaluations=info['evaluations']+additional)
    t = perf_counter()
    info['dispatch'].update(search_seconds=search,reserved=RESERVE,refine_wall=t-refine,
                            seed_wall=seed_wall,truck_wall=t-tick,pre_truck=before,
                            after=info.get('objective'))
    require(info['iterations']<=limit and info['seed']==SEED and info['objective_mode']=='total_cost',
            'Seed, objective or iterations changed')
    cpu_used = process_time()-cpu
    phase5.check(q,result)
    evidence.update(method=method, seed_id=identity(warm,q), waves=stats['wave_plans'],
                    source=source, initial_cost=info.get('warm_start_objective'),
                    final_id=identity(result,q) if result['feasible'] else None)
    if warm is not None:
        # Preserve the actual start independently of the timed final solution.
        fields = ('schema_version','model','policy_version','batch_mode','time_unit',
                  'e1_trips','e2_trips','container_pool_size','feasible')
        evidence['initial'] = {k:warm[k] for k in fields}
        evidence['initial']['assignment'] = warm.get('assignment',input_assignment(q))
    result.pop('audit',None)
    return dict(result=result, policy=policy, wall=t-start+charge, cpu=cpu_used+
                (first['cpu'] if first else 0.), first_seconds=charge, solver_seconds=search,
                iteration_limit=limit, locked_seed=source, locked_evaluations=locked, construction=evidence)
