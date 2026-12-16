"""Route topology, physical vehicle order, and optional container-wait links."""
from dataclasses import dataclass, field


@dataclass
class Route:
    layer: str
    base: str
    vehicle: int
    actions: list


@dataclass
class State:
    routes: dict = field(default_factory=lambda: dict(e1=[], e2=[]))
    reuse: list = field(default_factory=list)
    # Only the first decode of an imported timetable uses its loading floors.
    initial_loads: dict = field(default_factory=dict)

    def copy(self):
        # Actions and reuse links are immutable pairs. Copy all mutable lists,
        # including the order of the stops inside each truck visit.
        routes = {layer: [Route(r.layer, r.base, r.vehicle, r.actions.copy()) for r in rows]
                  for layer, rows in self.routes.items()}
        return State(routes, self.reuse.copy(), self.initial_loads.copy())


def groups(problem, route):
    result = []
    for oid, kind in route.actions:
        o = problem.order_map[oid]
        site = o.satellite if route.layer == 'e1' else o.customer
        if route.layer == 'e1' and result and result[-1][:2] == (site,kind):
            result[-1][2].append(oid)
        else:
            result.append((site, kind, [oid]))
    return result


def route_distance(problem, route):
    sites = [route.base]+[x[0] for x in groups(problem,route)]+[route.base]
    return sum(problem.distance(a,b) for a,b in zip(sites,sites[1:]))


def capacity_ok(problem, route):
    f = problem.fleet
    capw = f.e1_weight_cap if route.layer == 'e1' else f.e2_weight_cap
    capv = f.e1_volume_cap if route.layer == 'e1' else f.e2_volume_cap
    w = sum(problem.task(oid,kind)[1] for oid,kind in route.actions if kind == 'd')
    v = sum(problem.task(oid,kind)[2] for oid,kind in route.actions if kind == 'd')
    if w > capw+1e-7 or v > capv+1e-7:
        return False
    collecting = False
    for oid,kind in route.actions:
        if route.layer == 'e1':
            if collecting and kind == 'd':
                return False
            collecting = collecting or kind == 'p'
        sign = -1 if kind == 'd' else 1
        w += sign*problem.task(oid,kind)[1]; v += sign*problem.task(oid,kind)[2]
        if not -1e-7 <= w <= capw+1e-7 or not -1e-7 <= v <= capv+1e-7:
            return False
    return True
