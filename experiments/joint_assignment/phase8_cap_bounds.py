"""Post-run lower bounds conditional on each actual warehouse decision, in yuan."""
import argparse
from collections import defaultdict
from math import ceil, fsum, inf
from pathlib import Path
import json

import numpy as np

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact.free_bounds import _closure, _cover, _pool_floor, _safe, bound_info, site_floors
from tools.data.build_jakarta import csv_bytes
from .common import BOX, WASH
from .phase5_bounds import truck_floor
from .phase8_caps import PAIRS, first_path, load, plan, require
from .verify_phase8_caps import output_files


def stock_floor(p, bounds):
    """Integrate the forced occupation of each box over candidate intervals."""
    spans = []
    for o in p.orders:
        b = bounds['orders'][o.id]
        pre = b['issue_to_delivery'] + b['transfer_to_customer']
        post = o.service_time + o.min_use_time + b['pickup_to_ready'] + b['ready_to_clean']
        lo, hi = b['delivery_lb'], o.delivery_window[1]
        spans.append((lo-pre, lo+post, hi-pre, hi+post, o.count))
    ticks = np.unique([r[:4] for r in spans])
    i, j = np.triu_indices(len(ticks), 1)
    a, b = ticks[i], ticks[j]
    overlap = np.zeros(len(i), dtype=np.int64)
    for x, y, u, v, units in spans:
        early = np.minimum(b, y)-np.maximum(a, x)
        late = np.minimum(b, v)-np.maximum(a, u)
        overlap += units*np.maximum(0, np.minimum(early, late))
    return max(_pool_floor(p, bounds), int(((overlap+b-a-1)//(b-a)).max(initial=0)))


def radial(p, physical, d):
    """Truck visits forced by whole-order loads and disjoint loading windows."""
    f = p.fleet
    distances = {s: d[p.depot][s]+d[s][p.depot] for s in p.satellites}
    last, profile = 0., []
    for distance in sorted(set(distances.values())):
        block = [o for o in p.orders if distances[o.satellite] >= distance]
        if not block or distance <= last:
            continue
        units = sum(o.count for o in block)
        kg = fsum(o.goods_weight for o in block) + units*f.container_weight
        spans = [physical['orders'][o.id] for o in block]
        distinct, end = 0, -inf
        for window in sorted(spans, key=lambda r: r['issue_ub']):
            if window['issue_lb'] > end:
                distinct += 1
                end = window['issue_ub']
        trips = max(distinct, ceil((kg-units*1e-7)/f.e1_weight_cap),
                    ceil((units*f.container_volume-units*1e-7)/f.e1_volume_cap))
        profile.append((distance-last, units, trips))
        last = distance
    return lambda n: _safe(fsum(delta*max(trips, (boxes+n-1)//n) for delta, boxes, trips in profile))


def vans(p, d):
    """Drop pickups. A two-box van cannot leave carrying three orders."""
    f = p.fleet
    require(2*f.container_volume <= f.e2_volume_cap+1e-7 < 3*f.container_volume, 'Van volume')
    sites = defaultdict(list)
    for o in p.orders:
        sites[o.satellite].append(o)

    def pair(s, a, b):
        x, y = a.customer, b.customer
        units = a.count+b.count
        if (a.id == b.id or units*f.container_volume > f.e2_volume_cap+1e-7
                or a.goods_weight+b.goods_weight+units*f.container_weight > f.e2_weight_cap+1e-7):
            return (d[s][x]+d[x][s]+d[s][y]+d[y][s])/2
        return min(d[s][x]+d[x][y]+d[y][s], d[s][y]+d[y][x]+d[x][s])/2

    return _safe(fsum(_cover([[pair(s, a, b) for a in group] for b in group])
                      for s, group in sites.items()))


def limits(p, locked):
    """Return a bound function valid for the cap and the recorded policy."""
    k1, k2 = p.distance_cost['e1'], p.distance_cost['e2']
    physical = physical_bounds(p)
    free_stock = stock_floor(p, physical)
    sets = site_floors(p, physical)
    free = bound_info(p, sets)
    constant = WASH*p.total
    lower = max(free['total_cost'], free['transport']+BOX*free_stock+constant)
    subsets = {row[0]: row for row in sets[1]}
    d = _closure(p)
    curves = {'joint': (free_stock, {n: lower for n in range(free_stock, p.total+1)})}
    for name, mapping in [('fixed', input_assignment(p)), ('sequential', locked)]:
        if not mapping:
            continue
        if name == 'sequential' and mapping == input_assignment(p):
            curves[name] = curves['fixed']
            continue
        q = p.assigned(mapping)
        bound = physical_bounds(q)
        minimum = max(free_stock, stock_floor(q, bound))
        mask = sum(1 << i for i, s in enumerate(p.satellites) if s in set(mapping.values()))
        _, tour, _, _, local = subsets[mask]
        truck = max(tour, truck_floor(q, bound, d))
        van = vans(q, d)
        mileage = radial(q, bound, d)
        curve = {}
        for n in range(minimum, p.total+1):
            cost = k1*max(mileage(n), truck) + k2*van + BOX*n + constant
            curve[n] = max(lower, local+constant, cost)
        curves[name] = minimum, curve
    return curves


def compute(folder):
    manifest = json.loads((folder/'plan.json').read_bytes())
    require(manifest == plan(manifest['workers']), 'Different cap plan')
    groups = defaultdict(list)
    for job in manifest['tasks']:
        groups[job['file']].append(job)
    for index, (name, jobs) in enumerate(groups.items(), 1):
        p = load(PAIRS/name).with_options(free_assignment=True)
        first = json.loads(first_path(folder, jobs[0]).read_bytes())
        require(first['sha256'] == jobs[0]['sha256'], name)
        curves = limits(p, first['result'].get('assignment'))
        for j in jobs:
            floor, curve = curves.get(j['policy'], (None, {}))
            yield dict(key=j['key'], pool_lb=floor, cost_lb=min(
                (v for n, v in curve.items() if n <= j['cap']), default=None),
                status='no_assignment' if floor is None else 'cap_below_bound' if floor > j['cap'] else 'bounded')
        if index % 30 == 0:
            print(index, 'of', len(groups), 'inputs bounded', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    table = list(compute(args.folder))
    output_files(args.folder/'bounds', {'limits.csv': csv_bytes(table)}, args.check)
    print(len(table), 'policy-specific bounds')
