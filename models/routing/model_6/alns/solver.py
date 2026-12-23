"""No-batch ALNS policy and independent validation of the selected plan."""
from itertools import chain
import math
import random
import time

from models.common.no_batch.audit import audit_solution
from models.common.no_batch.instance import VERSION
from models.routing.alns.engine import Evaluation, OperatorWeights, Proposal, run_search
from models.routing.alns.search_control import ALNSParameters, SearchControl

from .construction import coordinated_initial_states, initial_states, lean_initial_states, priority, split_states
from .evaluator import evaluate, improve_pool
from .window_seeds import window_seeds
from .neighborhoods import DESTROY, FOCUSED, REPAIR, destroy, repair, mutate, short_route_proposals


def solve_alns(problem, max_time=120, max_iterations=5000, seed=42, *, initial_result=None, pool_search=True):
    if problem.model_number != 6:
        raise ValueError('M6 entry requires its own no-batch instance')
    if not math.isfinite(max_time) or max_time <= 0 or max_iterations < 0:
        raise ValueError('Invalid ALNS budget')
    if type(pool_search) is not bool:
        raise ValueError('pool_search must be boolean')
    if problem.free_assignment:
        from .assignment import search_assignments
        return search_assignments(problem, max_time, max_iterations, seed, initial_result, _solve_fixed, pool_search)
    return _solve_fixed(problem, max_time, max_iterations, seed, initial_result)


def _solve_fixed(problem, max_time, max_iterations, seed, initial_result):
    begun = time.perf_counter()
    deadline = begun + max_time
    rng = random.Random(seed)
    priorities = {layer: {(oid, kind): priority(problem, layer, (oid, kind))
                          for oid in problem.order_map for kind in ('d', 'p')}
                  for layer in ('e1', 'e2')}
    parameters = ALNSParameters(max_time, max_iterations, seed, segment_period=40)
    control = SearchControl(parameters, begun, time.perf_counter)
    weights = OperatorWeights(
        control, DESTROY + REPAIR + tuple(FOCUSED), segmented=True, keep_unused=True,
        accepted_reward=2.0, downhill_reward=2.0, credit_rejected_best=False,
    )
    current = best = best_state = None
    history = []
    evaluations = 0

    def key(value):
        tie = value['cost'] if problem.objective_mode == 'min_pool' else value['pool']
        return round(value['objective'], 10), round(tie, 10)

    def consider(state, value):
        nonlocal best, best_state
        if value and value['result']['feasible'] and (best is None or key(value) < key(best)):
            best, best_state = value, state.copy() if state is not None else None
            history.append(dict(seconds=time.perf_counter() - begun,
                                objective=value['objective'], pool=value['pool'], transport_cost=value['cost']))
            return True
        return False

    def score(value):
        penalty = max(0, value['pool'] - problem.pool_max) * max(100., value['cost'] * 10)
        if problem.transport_budget is not None:
            penalty += max(0, value['cost'] - problem.transport_budget) * 100
        objective = value['objective']
        if problem.objective_mode == 'min_pool':
            objective = objective * 10000 + value['cost']
        return objective + penalty

    def evaluate_state(state):
        nonlocal evaluations
        evaluations += 1
        return evaluate(problem, state) if state is not None else None

    def shorten_routes(state, value, limit):
        for candidate in short_route_proposals(problem, state, limit):
            tested = evaluate_state(candidate)
            if tested is None and candidate.reuse and time.perf_counter() < limit:
                # A wait chosen for the previous topology can create a cycle after a merge.
                candidate.reuse.clear()
                tested = evaluate_state(candidate)
            if (tested is not None and tested['pool'] > value['pool']
                    and problem.objective_mode == 'total_cost' and time.perf_counter() < limit):
                candidate, tested = improve_pool(problem, candidate, tested, limit, attempts=4)
            if tested is not None and score(tested) < score(value) - 1e-8:
                return candidate, tested
        return state, value

    seeds = []
    warm = None
    if initial_result is not None:
        from .warm_start import prepare_warm_start

        seed_state, warm = prepare_warm_start(problem, initial_result)
        # Keep an audited fallback even if the budget expires during import,
        # or the search representation cannot reproduce an explicit wait.
        consider(None, warm)
        seeds.append(seed_state)
    construction_limit = min(deadline, begun + max_time * .2)
    failed_seeds = []
    seed_candidates = []
    lean_seed_count = 0
    release_count = 0
    wave_count = wave_feasible = 0
    wave_best = None

    def lean_seeds():
        nonlocal lean_seed_count
        for state in lean_initial_states(problem, construction_limit):
            lean_seed_count += 1
            yield state

    def proposals():
        nonlocal release_count
        for seed in seeds:
            yield seed, False
        if not seeds:
            from .release import consolidated_returns, release_states
            until = min(construction_limit, begun + max_time*.085)
            for seed in chain(release_states(problem, until), consolidated_returns(problem, until)):
                release_count += 1
                yield seed, False
        limit = min(construction_limit, begun + min(1.2, max_time * .12))
        for seed in window_seeds(problem, limit):
            yield seed, True
        for seed in chain(coordinated_initial_states(problem, construction_limit),
                          initial_states(problem, deadline), lean_seeds()):
            yield seed, False

    for state, from_windows in proposals():
        if time.perf_counter() >= deadline:
            break
        if from_windows:
            wave_count += 1
        candidate = evaluate_state(state)
        # These floors belong to the imported route indices only. All new
        # schedules, including subsequent reuse trials, may move freely.
        state.initial_loads.clear()
        if candidate:
            state, candidate = improve_pool(problem, state, candidate, deadline, attempts=20)
            if from_windows and candidate['result']['feasible']:
                wave_feasible += 1
                if wave_best is None or candidate['objective'] < wave_best:
                    wave_best = candidate['objective']
            consider(state, candidate)
            value = score(candidate)
            seed_candidates.append((state, candidate))
            if current is None or value < current.score:
                current = Evaluation(value, state, candidate)
        else:
            failed_seeds.append(state)

    polish_limit = min(construction_limit, time.perf_counter() + 4.)
    for state, value in sorted(seed_candidates, key=lambda item: score(item[1]))[:3]:
        if time.perf_counter() >= polish_limit:
            break
        for _ in range(3):
            shortened, tested = shorten_routes(state, value, polish_limit)
            if shortened is state:
                break
            state, value = shortened, tested
            consider(state, value)
            if score(value) < current.score:
                current = Evaluation(score(value), state, value)

    polished_state = None

    initial_objective = best['objective'] if best else None
    initial_e1_trips = len(best['result']['e1_trips']) if best else None

    def propose(trial, iteration):
        nonlocal polished_state
        if iteration and iteration % 150 == 0 and best_state is not None:
            trial = Evaluation(score(best), best_state.copy(), best)
            if polished_state is not best_state:
                polished_state = best_state
                limit = min(deadline, time.perf_counter() + .35)
                shortened, tested = shorten_routes(best_state, best, limit)
                if shortened is not best_state:
                    return Proposal(trial, Evaluation(score(tested), shortened, tested))
        if trial is None:
            # Vary the vehicle order of a failed seed, falling back to split supply.
            state = rng.choice(failed_seeds).copy() if failed_seeds else next(split_states(problem))
            for routes in state.routes.values():
                rng.shuffle(routes)
            value = evaluate_state(state)
            if value is None:
                return Proposal(None)
            consider(state, value)
            trial = Evaluation(score(value), state, value)
        operators = ()
        draw = rng.random()
        if draw < .55:
            name = weights.choose(rng, tuple(FOCUSED))
            proposed = FOCUSED[name](problem, trial.state, trial.result, rng)
            operators = (name,)
        elif draw < .80:
            remove = weights.choose(rng, DESTROY)
            insert = weights.choose(rng, REPAIR)
            proposed, removed = destroy(problem, trial.state, trial.result, remove, rng)
            proposed = repair(problem, proposed, removed, insert, rng, deadline, priorities)
            operators = (remove, insert)
        else:
            proposed, _ = mutate(problem, trial.state, trial.result, rng)
        if time.perf_counter() >= deadline:
            return Proposal(trial, operators=operators, stop=True)
        tested = evaluate_state(proposed)
        if not tested:
            return Proposal(trial, operators=operators)
        if rng.random() < .2:
            proposed, tested = improve_pool(problem, proposed, tested, deadline, attempts=8)
        return Proposal(trial, Evaluation(score(tested), proposed, tested), operators)

    def remember(proposal, _iterations):
        return consider(proposal.candidate.state, proposal.candidate.result)

    def accept(proposal, iteration, _improved):
        score = proposal.current.score
        temperature = max(.001, max(1., score * .03) * (.01 ** control.progress(iteration - 1)))
        return control.accept(rng, score, proposal.candidate.score, temperature, joint=True)

    _, iterations, accepted = run_search(
        current, control, weights, propose, remember, accept, deadline=deadline,
    )
    info = dict(method='alns', status='FEASIBLE' if best else 'NO_SOLUTION_FOUND', seed=seed,
                runtime=time.perf_counter() - begun, iterations=iterations,
                evaluations=evaluations, accepted=accepted, operator_weights=weights.weights,
                operator_attempts=weights.attempts, operator_improvements=weights.improvements,
                initial_objective=initial_objective, initial_e1_trips=initial_e1_trips,
                lean_seed_count=lean_seed_count, release_seed_count=release_count,
                wave_seed_count=wave_count, wave_seed_feasible=wave_feasible, wave_seed_best=wave_best,
                incumbent_history=history, objective_mode=problem.objective_mode,
                pool_max=problem.pool_max, free_assignment=False, partial_collection=problem.partial_collection,
                proven_optimal=False, proven_infeasible=False,
                restricted_trip_domain=problem.restricted_trip_domain)
    result = best['result'] if best else dict(schema_version=3, model=6, policy_version=VERSION,
                                             batch_mode='no_batch', e1_trips=[], e2_trips=[], feasible=False)
    if warm is not None:
        info.update(warm_start_objective=warm['objective'], warm_start_retained=best is warm)
    result.update(solver='alns', model_module='models.routing.model_6.alns', solver_module=__name__, info=info)
    if best:
        audit = audit_solution(problem, result)
        if not audit['valid']:
            raise RuntimeError('M6 ALNS incumbent failed final independent audit')
        result.update(audit=audit, cost=audit['cost'], cost_components=audit['cost']['components'],
                      economic_profile_hash=problem.cost_profile.hash,
                      total_distance=sum(audit['distances'].values()))
        info.update(objective=audit['objective'], transport_cost=audit['transport_cost'])
    return result
