"""Offline diagnosis only. Historical routes and labels are never inputs to V9."""
from collections import Counter
from math import inf

from models.routing.model_6.alns.warm_start import from_result
from . import acceptance_search, repair_search, route_search, van_dispatch
from .audit_routes import measure
from .audit_vans import changes
from .common import EPS
from .gap_panel import problem, require
from .gap_search import Planner
from .van_queue import repack
from .van_screen import shorten
from .wash_schedule import retime


def depth_probe(j,old,base):
    """Enumerate without the fast screen and compare both depths at the same assignment."""
    require(old['assignment']==base['assignment'],j['key'])
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    q = p.assigned(base['assignment'])
    planner = Planner(p)
    menu = acceptance_search.bounded_menu(p)
    templates = [('v8_final',from_result(q,base).routes['e2']),
                 ('within',route_search.make_vans(planner,q,menu,True,False,inf)),
                 ('v7_reference_only',from_result(q,old).routes['e2'])]
    counts = Counter()
    for template,vans in templates:
        candidates = []
        for rank,(_,state) in enumerate(route_search.patterns(planner,q,vans,inf),1):
            if rank>repair_search.DEPTH:
                break
            val = retime(q,state,100000,inf,counts)
            if val:
                candidates.append((rank,val))
        for depth in (van_dispatch.PATTERNS,repair_search.DEPTH):
            options = [t for t in candidates if t[0]<=depth]
            line = dict(key=j['key'],template=template,depth=depth,feasible=len(options))
            if not options:
                yield line
                continue
            rank,best = options[0]
            for i,v in options[1:]:
                if v['objective']<best['objective']-EPS:
                    rank,best = i,v
            short = shorten(q,best['result'],inf,counts,100000) or best
            winner = short
            for relax in (True,False):
                trial = repack(planner,q,short['result'],inf,counts,100000,True,12,relax)
                if trial and trial['objective']<winner['objective']-EPS:
                    winner = trial
            r = dict(winner['result'],assignment=base['assignment'])
            checked = measure(p,r,j,True)
            require(abs(checked['objective']-winner['objective'])<EPS,j['key'])
            yield dict(line,rank=rank,truck_only=best['objective'],after_short=short['objective'],
                       after_queue=checked['objective'],trucks=checked['trucks'],pool=checked['pool'],
                       van_trips=checked['vans'],changed_partners=changes(base,r))


def pressure_trace():
    """Deterministic threshold tests on a virtual clock. No solver performance claims."""
    from .run_repair import admit

    scenarios = [('sustained',[(12.,35.)]*61,False,0),
                 ('resume',[(12.,35.)]*15+[(4.,25.)],True,1),
                 ('burst',[(4.,87.)]*4+[(4.,47.)],False,2),
                 ('normal',[(4.,25.)],False,3)]
    for name,trace,slow,slots in scenarios:
        t = [0.]
        def pause(seconds):
            t[0] += seconds
        def probe():
            load,busy = trace[int(t[0])]
            return dict(cores=8,load=load,busy=busy)
        gate = admit(slow,probe,lambda:t[0],pause)
        require(gate['slots']==slots and gate['wait']==len(trace)-1,name)
        yield dict(scenario=name,simulated_seconds=gate['wait'],samples=len(gate['readings']),
                   initial_load=trace[0][0],initial_busy=trace[0][1],final_load=trace[-1][0],
                   final_busy=trace[-1][1],slots=gate['slots'])
