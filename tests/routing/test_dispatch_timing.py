"""Paid dispatch timing, cross-model incumbents and archived price replay."""
from copy import deepcopy
import json
from math import nextafter, inf
from zipfile import ZipFile

import pytest

from models.common.cycle import load_instance
from models.common.cycle.audit import audit_solution
from models.common.dispatch import delay_departures
from models.common.no_batch import audit_solution as audit6, load_instance as load6
from models.common.no_batch.migration import migrate_cycle_result
from models.common.period_cost import same_period_cost
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.alns.evaluator import evaluate
from models.routing.model_6.alns.warm_start import from_result
from models.routing.service import solve_routing
from tools.configuration.loader import load_routing_case
from tools.data.build_jakarta import ROOT


def problem(model):
    load = load6 if model == 6 else load_instance
    config, fleet = load_routing_case(ROOT / 'small/CS1_007.csv', model=model)
    return load({**config, 'economic_config': str(ROOT / 'economic.json')}, fleet)


def saved(model):
    with ZipFile(ROOT / 'validation/schedules.zip') as archive:
        return json.loads(archive.read(f'CS1_007/M{model}.json'))['solution']


@pytest.mark.parametrize('model', range(1, 7))
def test_paid_initial_solution_is_scored_after_scheduling(model):
    p = problem(model)
    result = solve_routing(model=model, method='alns', problem=p, alns_time=3,
                           alns_iter=0, seed=42)
    checked = (audit6 if model == 6 else audit_solution)(p, result)
    assert checked['valid'] and checked['periodic_replay']['valid']
    assert checked['cost']['total'] == result['info']['objective']
    for trip in result['e2_trips']:
        first = trip['events'][0]
        travel = p.travel(trip['satellite_id'], p.order_map[first['order_id']].customer)
        assert trip['departure'] + travel == first['start']
    if model == 6:
        for layer in ('e1', 'e2'):
            for trip in result[layer + '_trips']:
                prep = (p.operating_policy.e1_load_time if layer == 'e1'
                        else p.operating_policy.e2_dispatch_prep_time)
                has_goods = any(e['kind'] == 'd' for e in trip['events'])
                assert trip['departure'] - trip['loading_start'] == (prep if has_goods else 0)


def test_dispatch_does_not_move_fixed_e1_or_service_times():
    p = problem(3)
    old = saved(3)
    plan = deepcopy(old)
    delay_departures(p, plan)
    assert plan['e1_trips'] == old['e1_trips']
    for a, b in zip(old['e2_trips'], plan['e2_trips']):
        assert a['departure'] <= b['departure']
        assert {**a, 'departure': b['departure']} == b
    assert plan['e2_trips'] != old['e2_trips']
    once = deepcopy(plan)
    delay_departures(p, plan)
    assert plan == once


def test_m6_seed_cost_and_first_decode_use_the_actual_input_prices():
    p, seed = migrate_cycle_result(problem(5), saved(5))
    target = problem(6)
    assert p.cost_profile.hash == target.cost_profile.hash
    assert p.cost_profile.config['currency'] == 'CNY'
    original = audit6(target, seed)
    assert original['valid']
    assert original['cost']['total'] == pytest.approx(saved(5)['cost']['total'])
    decoded = evaluate(target, from_result(target, seed))
    assert decoded['result']['feasible']
    assert decoded['objective'] <= original['objective'] + 1e-8
    assert decoded['issue'] == {
        oid: trip['loading_start']
        for trip in decoded['result']['e1_trips'] for event in trip['events']
        if event['kind'] == 'd' for oid in event['order_ids']
    }
    result = solve_alns(target, max_time=1, max_iterations=2, initial_result=seed)
    assert result['info']['objective'] <= original['objective'] + 1e-8
    assert result['audit']['periodic_replay']['valid']


@pytest.mark.parametrize('mode', ['total_cost', 'transport', 'min_pool'])
def test_m6_preserves_seed_even_if_no_time_remains_and_ignores_claims(mode):
    p = problem(6).with_options(objective=mode)
    # The archived M6 schedule interleaves deliveries and collections.
    # Reject it, then test preservation with the feasible M5 migration.
    with pytest.raises(ValueError, match='E1_PHASE_VIOLATION'):
        solve_alns(p, max_time=1e-12, initial_result=saved(6))
    _, seed = migrate_cycle_result(problem(5), saved(5))
    seed.update(info={'objective': -10, 'proven_optimal': True}, cost={'total': -10},
                audit={'valid': False}, feasible=False, economic_profile_hash='outdated')
    before = deepcopy(seed)
    checked = audit6(p, seed)
    result = solve_alns(p, max_time=1e-12, initial_result=seed)
    assert seed == before
    assert result['info']['warm_start_retained'] and not result['info']['proven_optimal']
    assert result['info']['warm_start_objective'] == result['info']['objective'] == checked['objective']
    assert result['cost'] == checked['cost'] and result['economic_profile_hash'] == p.cost_profile.hash
    assert result['audit']['valid'] and result['audit']['periodic_replay']['valid']
    for field in ('e1_trips', 'e2_trips'):
        assert result[field] == before[field] and result[field][0] is not seed[field][0]


def test_m6_invalid_warm_start_is_never_returned():
    _, seed = migrate_cycle_result(problem(5), saved(5))
    seed['e2_trips'][0]['events'][0]['start'] = 0
    with pytest.raises(ValueError, match='failed independent audit'):
        solve_alns(problem(6), max_time=1, initial_result=seed)


def test_archived_prices_only_tolerate_roundoff_in_the_sum():
    cost = saved(3)['cost']
    assert same_period_cost({**cost, 'total': nextafter(cost['total'], inf)}, cost)
    for invalid in (None, {'total': True}, {'total': float('nan')}, {'total': cost['total'] + .001},
                    {'currency': 'other'}, {'economic_profile_hash': 'changed'},
                    {'components': {**cost['components'], 'e2_work': 0}}):
        assert not same_period_cost({**cost, **invalid} if invalid else invalid, cost)


def test_bulk_fixed_work_window_uses_same_clock_across_models(tmp_path, monkeypatch):
    from experiments.runs import run_current_benchmark as runner

    windows = {}

    def capture(config, fleet, **kwargs):
        model = config['model']
        load = load6 if model == 6 else load_instance
        policy = load(config, fleet).operating_policy
        windows[model] = (policy.minutes(policy.cycle_start), policy.minutes(policy.cycle_end))
        return {'info': {'status': 'NOT_SOLVED'}}

    monkeypatch.setattr(runner, 'run_case', capture)
    monkeypatch.setattr(runner, 'run_no_batch', capture)
    runner.main(['--models', '1', '2', '3', '4', '5', '6', '--cases', 'S01',
                 '--solver', 'alns', '--seconds', '1', '--fixed-work-window', '--output', str(tmp_path)])
    assert windows == {m: (480, 1260) for m in range(1, 7)}
