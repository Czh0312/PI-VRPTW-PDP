"""Additional feasible witnesses under small caps. Separate from timed ALNS runs."""
import argparse
from collections import defaultdict
from functools import lru_cache
from itertools import combinations, permutations, product
import json
from math import ceil
from pathlib import Path
from random import Random
from zipfile import ZIP_DEFLATED, ZipFile

from models.common.no_batch.audit import audit_solution
from models.routing.model_6.alns.evaluator import evaluate
from models.routing.model_6.alns.state import Route, State
from .common import check_profile
from .phase7 import SIZES, paths, problems
from .phase7_cover import additional_plans


def search(p, fixed):
    """Wait for every prior truck or only the prior load of the same truck."""
    sites = sorted(p.satellites, key=lambda s: (p.distance(p.depot, s), s))
    rng = Random(42)
    orders = p.order_map
    source = {o.id: o.satellite for o in p.orders}

    @lru_cache(None)
    def line(at, remaining):
        if not remaining:
            return 0., ()
        return min((p.distance(at, s)+d, (s,)+path) for i, s in enumerate(remaining)
                   for d, path in [line(s, remaining[:i]+remaining[i+1:])])

    @lru_cache(None)
    def routes(used):
        if len(used) <= 2:
            return [(s,) for s in used]
        choices = []
        for k in range(1, len(used)):
            for left in combinations(used, k):
                if used[0] not in left:
                    continue
                a, x = line(p.depot, left)
                b, y = line(p.depot, tuple(s for s in used if s not in left))
                choices.append((max(a, b)+4*max(len(x), len(y)), a+b, [x, y]))
        return min(choices)[2]

    @lru_cache(None)
    def pair(site, ids, singles):
        if not ids:
            return 0., ()
        choices = []
        for j in range(0 if singles else 1, 1 if len(ids) == singles else len(ids)):
            if j == 0:
                group, tail = ids[:1], ids[1:]
            else:
                group, tail = (ids[0], ids[j]), ids[1:j]+ids[j+1:]
            def length(seq):
                places = [site, *(orders[i].customer for i in seq), site]
                return sum(p.distance(x, y) for x, y in zip(places, places[1:]))
            # Serve both deliveries before starting the two return visits.
            seq = min((length(a+b), a, b) for a in permutations(group) for b in permutations(group)
                      if orders[a[0]].delivery_window[0] <= orders[a[-1]].delivery_window[0])
            d, rest = pair(site, tail, singles-int(j == 0))
            choices.append((d+seq[0], (seq[1:],)+rest))
        return min(choices)

    def candidate(waves, active, split, many_singles):
        mapping, state, previous = {}, State(), []
        same_truck = []
        for wave in waves:
            by_site = defaultdict(list)
            if fixed or len(active) == 1:
                for oid in wave:
                    by_site[source[oid] if fixed else active[0]].append(oid)
            else:
                a, b = active
                ordered = sorted(wave, key=lambda i: p.distance(a, orders[i].customer)-p.distance(b, orders[i].customer))
                count = sum(p.distance(a, orders[i].customer) <= p.distance(b, orders[i].customer) for i in ordered)
                if split:
                    count = ceil(len(ordered)/2)
                count = max(len(wave)-8, min(count, 8))
                for i, oid in enumerate(ordered):
                    by_site[a if i < count else b].append(oid)
            current = []
            for s, ids in by_site.items():
                if len(ids) > 2*p.fleet.e2_per_sat_count:
                    return
                mapping.update({orders[oid].customer: s for oid in ids})
                singles = min(len(ids), 8-len(ids)) if many_singles else len(ids) % 2
                for v, (out, back) in enumerate(pair(s, tuple(sorted(ids)), singles)[1]):
                    actions = [(i, 'd') for i in out]+[(i, 'p') for i in back]
                    state.routes['e2'].append(Route('e2', s, v, actions))
            for v, path in enumerate(routes(tuple(sorted(by_site)))):
                actions = [(i, kind) for kind, stops in [('d', path), ('p', path[::-1])]
                           for s in stops for i in by_site[s]]
                first = actions[0][0]
                state.reuse.extend((last, first) for last in previous)
                if v < len(previous):
                    same_truck.append((previous[v], first))
                current.append(first)
                state.routes['e1'].append(Route('e1', p.depot, v, actions))
            previous = current
        assigned = p.assigned(mapping)
        for links in (state.reuse, same_truck):
            state.reuse = links
            val = evaluate(assigned, state)
            if val and val['result']['feasible']:
                r = val['result']
                return val['pool'], val['objective'], {k: r[k] for k in ('model', 'policy_version', 'e1_trips', 'e2_trips')} | dict(assignment=mapping)

    best = {}
    # These cases have two wide outer windows and a short afternoon peak.
    # Split the wide windows, preserving late releases on the last trip.
    bands = [[], [], []]
    for o in p.orders:
        start = o.delivery_window[0]//3600
        bands[0 if start < 14 else 1 if start < 18 else 2].append(o.id)
    alternatives = [()] if fixed else [(sites[0],)] + [(sites[0], s) for s in sites[1:]]
    for active in alternatives:
        for attempt in range(32 if p.total == 20 else 4):
            waves = []
            for i, band in enumerate(bands):
                ids = sorted(band, key=lambda oid: (source[oid], oid))
                if attempt:
                    rng.shuffle(ids)
                if i == 2:
                    ids.sort(key=lambda oid: orders[oid].delivery_window[0])
                if i == 1 or (attempt%10 in (8, 9) and i == 2*(attempt%10-8) and len(ids) <= 12):
                    waves.append(ids)
                else:
                    cut = (len(ids)+attempt%2)//2 + (0 if attempt < 10 else (attempt//2)%5-2)
                    waves.extend([ids[:cut], ids[cut:]])
            for split, singles in product([False, True] if len(active) == 2 else [False], [False, True]):
                val = candidate([w for w in waves if w], active, split, singles)
                if val:
                    count, cost, result = val
                    if count not in best or cost < best[count][0]:
                        best[count] = cost, result
    if not fixed and p.total > 7:
        for n, item in additional_plans(p).items():
            if n not in best or item[0] < best[n][0]:
                best[n] = item
    return {n: r for n, (_, r) in best.items()}


def run(folder):
    check_profile()
    with ZipFile(folder/'waves.zip', 'x', compression=ZIP_DEFLATED) as archive:
        for n in SIZES:
            for path in paths(n):
                p = problems(path)[6]
                for policy in ('joint', 'fixed'):
                    q = p.with_options(free_assignment=policy == 'joint', pool_max=n)
                    plans = search(q, policy == 'fixed')
                    for cap, r in plans.items():
                        a = audit_solution(q.with_options(pool_max=cap), r)
                        if not a['valid'] or not a['periodic_replay']['valid'] or a['minimum_pool_for_schedule'] != cap:
                            raise ValueError('Invalid wave schedule')
                    archive.writestr(f'{path.stem}_{policy}.json', json.dumps(plans, allow_nan=False))
                    print(path.stem, policy, list(plans), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    run(parser.parse_args().folder)
