"""Ordinary 20-order nearest-site policy. Recover missing seeds on the original clock."""
import argparse
from collections import Counter
from itertools import islice
from pathlib import Path
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.construction import initial_states
from models.routing.model_6.alns.state import Route, capacity_ok, groups, route_distance
from models.routing.model_6.alns.warm_start import from_result
from . import acceptance_search as v5, compare_collection, fair_panel, phase5, stable_search
from .common import EPS
from .gap_panel import ARCHIVE, caps, problem, read, require, route, sha, source
from .phase8_pilot import source_hashes
from .stable_seed import identity
from .strict_experiment import SECONDS, SEED
from .wash_schedule import retime

ATTEMPTS, BEAM, ROUNDS = 12, 4, 8
PASSES, MOVES = 8, 32
MARGIN = .6
LIMIT = phase5.ITERATIONS


def snapshot(q, r):
    keys = ('schema_version', 'model', 'policy_version', 'batch_mode', 'time_unit',
            'e1_trips', 'e2_trips', 'container_pool_size', 'feasible')
    return dict({k: r[k] for k in keys}, assignment=input_assignment(q))


def insertions(q, current, stop):
    """Move a whole delivery or pickup stop, including within its current trip."""
    state = from_result(q, current)
    trucks = state.routes['e1']
    lengths = [route_distance(q, t) for t in trucks]
    stops = [[[(oid, kind) for oid in ids] for _, kind, ids in groups(q, t)] for t in trucks]
    ranked = []
    for i, source in enumerate(stops):
        for k, moved in enumerate(source):
            rest = source[:k] + source[k+1:]
            outgoing = Route('e1', q.depot, trucks[i].vehicle, sum(rest, []))
            delta = (route_distance(q, outgoing) if rest else 0) - lengths[i]
            for j, target in enumerate(stops):
                if perf_counter() >= stop:
                    return
                dest = rest if i == j else target
                for pos in range(len(dest)+1):
                    actions = sum(dest[:pos]+[moved]+dest[pos:], [])
                    new = Route('e1', q.depot, trucks[j].vehicle, actions)
                    if not capacity_ok(q, new):
                        continue
                    change = route_distance(q, new) - lengths[j] + (0 if i == j else delta)
                    if change < -EPS:
                        ranked.append((change, i, j, outgoing, new))
    seen = set()
    for _, i, j, outgoing, new in sorted(ranked, key=lambda t: t[0]):
        trial = state.copy()
        trial.routes['e1'][i] = outgoing
        trial.routes['e1'][j] = new
        if not outgoing.actions and i != j:
            del trial.routes['e1'][i]
        token = tuple((t.vehicle, tuple(t.actions)) for t in trial.routes['e1'])
        if token not in seen:
            seen.add(token)
            yield trial


def schedule(p):
    require(p.free_assignment and p.partial_collection and p.order_count == p.total == 20
            and p.objective_mode == 'total_cost' and not p.restricted_trip_domain
            and p.fleet.e1_count == 2 and p.fleet.e2_per_sat_count == 4
            and p.fleet.e1_volume_cap >= p.total*p.fleet.container_volume, 'Ordinary 20-order nearest sites')
    start, cpu = perf_counter(), process_time()
    stop = start + SECONDS - MARGIN
    # Keep the complete V5 search as a measured prefix. A missing start is
    # observable from this call, without consulting any previous experiment.
    prefix = v5.schedule(p, 'fixed', None)
    baseline = prefix['result']
    old = baseline['info']
    q = p.assigned(input_assignment(p))
    missing = prefix['construction']['seed_id'] is None
    counts, candidates, unique, runs = Counter(evaluated=0), [], {}, []
    limit = LIMIT - max(old['iterations'], old['evaluations'])
    best = baseline if baseline['feasible'] else None
    price = old.get('objective') if best else float('inf')
    history = list(old['incumbent_history'])

    def active():
        return perf_counter() < stop and counts['evaluated']+counts['alns_tried'] < limit

    def offer(r, stage):
        nonlocal best, price
        cost = r['audit']['objective']
        if cost < price-EPS:
            best, price = r, cost
            history.append(dict(stage=stage, seconds=perf_counter()-start, objective=cost,
                                pool=r['container_pool_size'], transport_cost=r['audit']['transport_cost']))

    def polish(r, cost, prices):
        for _ in range(PASSES):
            if not active():
                break
            for trial in islice(insertions(q, r, stop), MOVES):
                if not active():
                    return r
                counts['insertions'] += 1
                move = retime(q, trial, limit-counts['alns_tried'], stop, counts)
                if move and move['objective'] < cost-EPS:
                    r, cost = move['result'], move['objective']
                    prices.append(cost)
                    offer(r, 'insert')
                    break
            else:
                break
        return r

    prefix_moves = []
    if missing:
        for i, state in enumerate(islice(initial_states(q, stop), ATTEMPTS)):
            if not active():
                break
            trial = retime(q, state, limit, stop, counts)
            candidates.append(None)
            if not trial:
                continue
            r = trial['result']
            token = identity(r, q)
            candidates[i] = dict(objective=trial['objective'], seed_id=token)
            unique.setdefault(token, (i, r))
            offer(r, 'recovery')
        seeds = sorted(unique.values(), key=lambda item: item[1]['audit']['objective'])[:BEAM]
        for i, r in seeds:
            if not active():
                break
            row = dict(index=i, initial=snapshot(q, r), costs=[], moves=[])
            runs.append(row)
            for _ in range(ROUNDS):
                if not active():
                    break
                before = r['audit']['objective']
                for fn in (stable_search.trajectory, stable_search.van_search):
                    if not active():
                        break
                    value = fn(q, r, stop, counts, limit-counts['alns_tried'])
                    if value and value['objective'] < r['audit']['objective']-EPS:
                        r = value['result']
                if active():
                    extra = v5.coordinate(q, dict(r, info=dict(objective=r['audit']['objective'])),
                                          stop, counts, limit-counts['alns_tried'], True)
                    if extra:
                        r = extra
                row['costs'].append(r['audit']['objective'])
                offer(r, 'refine')
                if r['audit']['objective'] >= before-EPS:
                    break
            r = polish(r, r['audit']['objective'], row['moves'])
            row['final'] = snapshot(q, r)
        if baseline['feasible']:
            polish(baseline, old['objective'], prefix_moves)
    cutoff = (not active() or any(t['reason'] != 'complete' for t in old['dispatch']['stages'])
              or bool(prefix['construction'].get('timeout') or prefix['construction'].get('recovery_cutoff'))
              or counts['alns_tried'] != stable_search.ALNS_STEPS*sum(len(t['costs']) for t in runs))
    search_seconds = perf_counter()-start
    info = dict(old, method='nearest_recovery', partial_collection=True, incumbent_history=history,
                iterations=old['iterations']+counts['alns_tried'])
    result = v5.old._finalize(q, dict(baseline, info=info), best, input_assignment(q), counts, start)
    if best:
        history.pop()
        result.pop('audit')
        info['warm_start_retained'] = old.get('warm_start_retained', False) and best is baseline
    result.update(solver='nearest_recovery', solver_module=__name__)
    phase5.check(q, result)
    require(max(info['iterations'], info['evaluations']) <= LIMIT, 'Nearest-site budget')
    return dict(prefix=prefix, prefix_moves=prefix_moves, candidates=candidates, runs=runs, result=result, cutoff=cutoff,
                search_seconds=search_seconds, wall=perf_counter()-start, cpu=process_time()-cpu)


def plan():
    for name in ('panel.json', 'evidence/files.json'):
        require(sha(ARCHIVE/name) == compare_collection.LOCKS[name], name)
    tasks = [j for j in read(ARCHIVE/'panel.json')['tasks']
             if (j['scenario'], j['orders'], j['policy']) == ('strict', 20, 'fixed')]
    require(len(tasks) == len({j['key'] for j in tasks}) == 140 and
            all(j['seconds'] == SECONDS and j['seed'] == SEED and '01' <= j['case'][-2:] <= '07'
                and j['boxes'] == 20 and j['model'] == 6 for j in tasks) and
            Counter(t['cap'] for t in tasks) == {20: 35, 16: 35, 12: 35, 10: 35}, 'Development cases')
    modules = ('nearest_recovery', 'acceptance_search', 'stable_search', 'stable_seed', 'dispatch_v2',
               'recovery_seed', 'return_waves', 'wash_schedule', 'fair_panel', 'run_repair',
               'wave_candidates', 'strict_experiment', 'gap_panel', 'compare_collection')
    return dict(workers=3, seconds=SECONDS, iterations=LIMIT, seed=SEED, tasks=tasks, arms=list(fair_panel.ARMS),
                attempts=ATTEMPTS, beam=BEAM, rounds=ROUNDS, passes=PASSES, moves=MOVES,
                margin=MARGIN, partial_collection=True,
                sources={n: source(n) for n in modules}, models=source_hashes())


def solve(root, arm, j):
    dest = route(root, arm, j)
    require(not dest.exists(), dest)
    rec = schedule(problem(j).with_options(pool_max=j['cap'], free_assignment=True))
    caps.save(dest, dict(arm=arm, job=j, **rec))
    return dict(key=j['key'], wall=rec['wall'], cpu=rec['cpu'], cutoff=rec['cutoff'], sha256=sha(dest))


def run(root, resume=False):
    cfg = plan()
    if not resume:
        root.mkdir(exist_ok=False, parents=True)
        for a in cfg['arms']:
            (root/a/'routes').mkdir(parents=True)
        caps.save(root/'plan.json', cfg)
    require(read(root/'plan.json') == cfg, 'Protocol changed')
    fair_panel.waves(root, 'dispatch', cfg, solve, resume)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, args.resume)
