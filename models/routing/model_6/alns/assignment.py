"""Explore customer assignments under one budget, rebuilding both fleets per trial."""
from itertools import combinations
from math import ceil
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_reported_solution
from models.common.no_batch.instance import VERSION


def _neighbors(problem, base):
    customers = tuple(base)
    sites = sorted(set(base.values()))
    for source in sites:
        for target in sites:
            if source != target:
                yield {c: target if s == source else s for c, s in base.items()}
    # Try inexpensive relocations first. Interleave exchanges so both moves
    # are available even when the trial budget is smaller than the neighborhood.
    moves = sorted((problem.distance(s, c) - problem.distance(base[c], c), c, s)
                   for c in customers for s in problem.satellites if s != base[c])
    swaps = ((a, b) for a, b in combinations(customers, 2) if base[a] != base[b])
    for _, c, s in moves:
        yield {**base, c: s}
        pair = next(swaps, None)
        if pair:
            a, b = pair
            yield {**base, a: base[b], b: base[a]}
    for a, b in swaps:
        yield {**base, a: base[b], b: base[a]}


def search_assignments(problem, seconds, iterations, seed, initial, solve_fixed, pool_search):
    start = perf_counter()
    deadline = start + seconds
    home = input_assignment(problem)
    sites = sorted(problem.satellites, key=lambda s: (problem.distance(problem.depot, s), s))
    nearest = {c: min(sites, key=lambda s: (problem.distance(s, c), s)) for c in home}
    best = best_key = None
    history, seen = [], set()
    attempted = feasible = used = evaluations = accepted = 0
    # Reserve construction time for each trial and leave longer searches a
    # bounded set of candidates. Zero iterations still allows construction.
    limit = min(2 + len(sites) + 2 * len(home), max(1, int(seconds / max(.08, .01 * problem.total))))
    if len(sites) == 1:
        limit = 1
    # Reserve half of both budgets for a longer search at the best sites.
    explore_until = deadline if limit == 1 else start + seconds / 2
    explore_iterations = iterations if limit == 1 else iterations // 2
    warm_objective = None
    retained = False
    starter, constructed = None, 0
    if pool_search and limit > 1:
        from .supply import supply_seed
        starter, constructed = supply_seed(problem, start + min(2., seconds * .22))
        evaluations += constructed

    def candidates():
        if initial is not None:
            if (initial.get('info') or {}).get('free_assignment') and 'assignment' not in initial:
                raise ValueError('Missing customer assignment in free M6 warm start')
            yield initial.get('assignment', home), initial
        if starter:
            yield starter
        yield home, None
        yield nearest, None
        for site in sites:
            yield dict.fromkeys(home, site), None
        origin = best['assignment'] if best else nearest
        yield from ((a, None) for a in _neighbors(problem, origin))
        if origin != nearest:
            yield from ((a, None) for a in _neighbors(problem, nearest))

    def consider(assignment, warm, slots, *, refine=False):
        nonlocal attempted, feasible, used, evaluations, accepted, best, best_key, warm_objective, retained
        fixed = problem.assigned(assignment)
        stop = deadline if refine else explore_until
        remaining = (iterations if refine else explore_iterations) - used
        budget = max(1e-9, (stop - perf_counter()) / slots)
        r = solve_fixed(fixed, budget, ceil(remaining / slots), seed + attempted, warm)
        attempted += 1
        info = r['info']
        if warm is not None and warm is initial:
            warm_objective = info['warm_start_objective']
        used += info['iterations']
        evaluations += info['evaluations']
        accepted += info['accepted']
        if not r['feasible']:
            return
        feasible += 1
        r['assignment'] = dict(assignment)
        tie = info['transport_cost'] if problem.objective_mode == 'min_pool' else r['container_pool_size']
        key = round(info['objective'], 10), round(tie, 10)
        if best is None or key < best_key:
            best, best_key = r, key
            retained = bool(warm is initial and info.get('warm_start_retained'))
            history.append(dict(seconds=perf_counter() - start, objective=info['objective'],
                                pool=r['container_pool_size'], transport_cost=info['transport_cost']))

    for proposed, warm in candidates():
        if attempted >= limit or (perf_counter() >= explore_until and (attempted or initial is None)):
            break
        # Validate an imported schedule before treating its mapping as a seed.
        if warm is None and tuple(proposed[c] for c in home) in seen:
            continue
        consider(proposed, warm, limit - attempted)
        seen.add(tuple(proposed[c] for c in home))
    if used < iterations and perf_counter() < deadline:
        # If brief constructions all failed, try the input sites for longer.
        target = best['assignment'] if best else home
        consider(target, best, 1, refine=True)
        seen.add(tuple(target[c] for c in home))

    result = best or dict(schema_version=3, model=6, policy_version=VERSION, batch_mode='no_batch',
                          solver='alns', model_module='models.routing.model_6.alns', solver_module=__name__,
                          e1_trips=[], e2_trips=[], feasible=False)
    info = dict(method='alns', free_assignment=True, partial_collection=problem.partial_collection,
                status='FEASIBLE' if best else 'NO_SOLUTION_FOUND',
                seed=seed, iterations=used, accepted=accepted, evaluations=evaluations,
                pool_search=pool_search, supply_evaluations=constructed,
                supply_objective=starter[1]['audit']['objective'] if starter else None,
                supply_pool=starter[1]['container_pool_size'] if starter else None,
                assignment_candidates=len(seen), searches=attempted, feasible_searches=feasible,
                incumbent_history=history, objective_mode=problem.objective_mode, pool_max=problem.pool_max,
                restricted_trip_domain=problem.restricted_trip_domain, proven_optimal=False, proven_infeasible=False)
    if best:
        info.update(objective=best['info']['objective'], transport_cost=best['info']['transport_cost'])
    if initial is not None:
        info.update(warm_start_objective=warm_objective, warm_start_retained=retained)
    result['info'] = info
    if best:
        result['audit'] = audit_reported_solution(problem, result)
        if not result['audit']['valid']:
            raise RuntimeError('Free-assignment M6 ALNS incumbent failed independent audit')
    info['runtime'] = perf_counter() - start
    return result
