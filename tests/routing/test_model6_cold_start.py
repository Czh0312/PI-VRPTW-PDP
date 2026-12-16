"""Independent M6 construction, neighborhood and cold-start regressions."""
from collections import Counter
from copy import deepcopy
import random

import pytest

from models.common.no_batch import audit_solution, load_instance
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.alns.consolidation import consolidated_states
from models.routing.model_6.alns.construction import split_states
from models.routing.model_6.alns.evaluator import evaluate
from models.routing.model_6.alns.neighborhoods import (
    FOCUSED, compact_fleet, destroy, insertion_options, local_exchange, paired_swap, truck_blocks,
)
from models.routing.model_6.alns.replenishment import replenishment_states
from models.routing.model_6.alns.state import groups
from tests.routing.test_model6_no_batch import tiny
from tools.configuration.loader import load_routing_case
from tools.data.build_jakarta import ROOT


def jakarta(case='medium/CS1_020'):
    return load_instance(*load_routing_case(ROOT / (case + '.csv'), model=6))


def actions(state, layer):
    return Counter(action for route in state.routes[layer] for action in route.actions)


@pytest.mark.parametrize('case', ('small/CS2_007', 'medium/CS1_020', 'large/CS3_050'))
def test_compact_supply_and_return_cover_each_active_site(case):
    p = jakarta(case)
    active = {o.satellite for o in p.orders}
    seed = next(consolidated_states(p))
    result = evaluate(p, seed)['result']
    audit = audit_solution(p, result)
    assert audit['valid'] and audit['periodic_replay']['valid']
    assert audit['e1_vehicle_count'] == 1 and audit['e1_trip_count'] == 2
    for trip, kind in zip(result['e1_trips'], ('d', 'p')):
        assert Counter(e['site_id'] for e in trip['events']) == Counter(active)
        assert all(e['kind'] == kind for e in trip['events'])
        assert sum(e['quantity'] for e in trip['events']) == p.total
    assert audit['container_balance']['returned_to_depot'] == p.total


def test_compact_seed_is_optional_under_capacity_pool_and_trip_limits():
    p = tiny()
    assert not list(consolidated_states(p.with_options(pool_max=0)))
    assert not list(consolidated_states(p.with_options(objective='min_pool')))
    assert not list(consolidated_states(p.with_options(e1_max_trips_per_vehicle=1)))
    p.fleet.e1_weight_cap = 3  # two full boxes weigh four in total
    assert not list(consolidated_states(p))
    result = solve_alns(p, max_time=2, max_iterations=0)
    # Two mixed delivery/collection trips are legal. What cannot fit is
    # a single departure carrying both loaded boxes (4 > 3).
    assert result['audit']['valid'] and result['audit']['periodic_replay']['valid']
    assert result['info']['initial_e1_trips'] == len(result['e1_trips']) >= 2
    loads = [[oid for event in trip['events'] if event['kind'] == 'd'
              for oid in event['order_ids']] for trip in result['e1_trips']]
    assert sorted(oid for load in loads for oid in load) == sorted(p.order_map)
    assert all(sum(p.task(oid, 'd')[1] for oid in load) <= p.fleet.e1_weight_cap for load in loads)


def test_replenishment_covers_shortfall_after_washing_before_search():
    p = jakarta('large/CS4_050').with_options(pool_max=36)
    assert not list(consolidated_states(p.with_options(pool_max=24)))
    # Verify the original four-trip construction itself. Other cold-start
    # topologies can beat it on cost while using more physical trips.
    reference = min((v for s in replenishment_states(p)
                     if (v := evaluate(p, s)) and v['result']['feasible']),
                    key=lambda v: v['objective'])
    assert reference['pool'] == 36
    first, early, late, final = reference['result']['e1_trips']
    assert [sum(e['quantity'] for e in t['events']) for t in (first, early, late, final)] == [36, 14, 14, 36]
    assert late['loading_start'] >= early['return_complete'] + p.operating_policy.cleaning_duration
    assert reference['result']['audit']['periodic_replay']['valid']

    result = solve_alns(p, max_time=5, max_iterations=0, seed=97)
    assert result['feasible'] and result['audit']['periodic_replay']['valid']
    assert result['info']['iterations'] == 0
    assert result['info']['objective'] <= reference['objective'] + 1e-6
    assert result['container_pool_size'] <= 36
    assert result['audit']['container_balance'] == dict(issued=50, returned_to_depot=50)


def priced_fleet():
    # Keep fleet-compaction tests on the original per-vehicle charge.
    config, fleet = load_routing_case(ROOT / 'medium/CS1_020.csv', model=6)
    return load_instance({**config, 'economic_config': str(ROOT / 'economic.json')}, fleet)


def test_single_trip_per_vehicle_uses_two_trucks_and_respects_turnaround():
    p = priced_fleet().with_options(e1_max_trips_per_vehicle=1)
    seed = next(consolidated_states(p))
    value = evaluate(p, seed)
    assert value['result']['audit']['e1_vehicle_count'] == 2
    assert value['result']['audit']['periodic_replay']['valid']
    assert compact_fleet(p, seed, value, random.Random(0)) is None


def test_vehicle_reuse_can_drop_an_unneeded_truck():
    p = priced_fleet()
    seed = next(consolidated_states(p))
    seed.routes['e1'][1].vehicle = 1
    before = evaluate(p, seed)
    compacted = compact_fleet(p, seed, before, random.Random(0))
    after = evaluate(p, compacted)
    assert after['result']['feasible'] and after['result']['audit']['e1_vehicle_count'] == 1
    assert before['objective'] - after['objective'] == pytest.approx(
        p.cost_profile.rates['e1_vehicle_cost_per_cycle'])
    assert seed.routes['e1'][1].vehicle == 1


@pytest.mark.parametrize('move', (truck_blocks, local_exchange, paired_swap))
def test_focused_moves_preserve_tasks_and_leave_input_untouched(move):
    p = jakarta()
    seed = next(consolidated_states(p))
    value = evaluate(p, seed)
    original = deepcopy(seed)
    rng = random.Random(42)
    trial = next(s for _ in range(100) if (s := move(p, seed, value, rng)) is not None)
    assert original == seed and trial != original
    assert actions(trial, 'e1') == actions(seed, 'e1')
    assert actions(trial, 'e2') == actions(seed, 'e2')
    if move == truck_blocks:
        assert trial.routes['e2'] == seed.routes['e2']
        for old, new in zip(seed.routes['e1'], trial.routes['e1']):
            assert sorted(groups(p, old)) == sorted(groups(p, new))
    else:
        assert trial.routes['e1'] == seed.routes['e1']
        assert all(p.order_map[oid].satellite == r.base for r in trial.routes['e2'] for oid, _ in r.actions)
    trial.routes['e1'][0].actions.pop()
    trial.reuse.append(('abc', 'def'))
    trial.initial_loads['e1', 0] = 100
    assert original == seed


def test_repair_reuses_matching_handoff_and_deduplicates_vehicle_positions():
    p = jakarta('large/CS1_050')
    state = next(consolidated_states(p))
    rng = random.Random(7)
    _, removed = destroy(p, state, evaluate(p, state), 'route_orders', rng)
    assert 1 <= len(removed) <= 4
    oid, kind = state.routes['e1'][0].actions.pop(0)
    opts = insertion_options(p, state, 'e1', (oid, kind), rng)
    assert opts == [(0, ('insert', 0, 0, 0))]
    opts = insertion_options(p, state, 'e2', (oid, kind), rng)
    positions = [(v, i) for _, (mode, i, _, v) in opts if mode == 'new']
    at_site = [r for r in state.routes['e2'] if r.base == p.order_map[oid].satellite]
    for v in range(p.fleet.e2_per_sat_count):
        count = sum(r.vehicle == v for r in at_site)
        expected = count + 1 if count < p.operating_policy.e2_max_trips_per_vehicle else 0
        assert sum(vehicle == v for vehicle, _ in positions) == expected


def test_cold_search_reports_seed_and_preserves_its_upper_bound():
    p = jakarta()
    old = min(v['objective'] for s in split_states(p)
              if (v := evaluate(p, s)) and v['result']['feasible'])
    initial = solve_alns(p, max_time=5, max_iterations=0)
    result = solve_alns(p, max_time=5, max_iterations=100, seed=42)
    info = result['info']
    assert 'warm_start_objective' not in info
    assert info['initial_objective'] == initial['info']['objective'] < old
    assert info['initial_e1_trips'] == 2
    assert info['iterations'] == 100
    assert sum(info['operator_attempts'][name] for name in FOCUSED) > 0
    assert info['objective'] <= info['initial_objective']
    assert result['audit']['periodic_replay']['valid'] and not info['proven_optimal']
