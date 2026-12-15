"""Check full coverage, delayed returns and the public calendar/physical contract."""
from collections import Counter
from math import inf

import pytest

from models.common.cycle import load_instance
from models.routing.model_5.alns.evaluator import JointEvaluator
from models.routing.model_5.alns.wave_seeds import wave_seeds
from tools.configuration.loader import load_routing_case

def _case(name, seconds=None):
    cfg, fleet = load_routing_case(name, model=5, use_pool_config=False)
    if seconds:
        cfg = {**cfg, 'joint_batch_options': {**cfg['joint_batch_options'],
                                              'calendar_decision_grid_seconds': seconds}}
    return load_instance(cfg, fleet)


def _valid_starts(parent, k):
    tasks = Counter((o.id, kind) for o in parent.orders for kind in ('d', 'p'))
    for bounds, assignment, state in wave_seeds(parent.for_count(k), inf):
        assert Counter(task for trip in state['e2'] for task in trip['tasks']) == tasks
        assert set(assignment) == {o.id for o in parent.orders}
        assert len(set(assignment.values())) == k
        assert parent.proposed_boundaries(k, bounds) == bounds
        child = parent.fixed_calendar(k, bounds)
        if any(b not in child.legal_batches[oid] for oid, b in assignment.items()):
            continue
        cuts = {b: min(hi, max(lo, state['cutoffs'][b]))
                for b, (lo, hi) in child.cutoff_bounds.items()}
        state['cutoffs'] = child.proposed_cutoffs(cuts)
        assert child.validated_cutoffs(state['cutoffs']) == state['cutoffs']
        cost, plan, issues = JointEvaluator(child)(assignment, state)
        if plan is not None:
            assert not issues and plan['audit']['valid']
            assert plan['audit']['periodic_replay']['valid']
            assert cost == pytest.approx(plan['info']['objective'])
            yield plan


@pytest.mark.parametrize('name,k,pool', [('S03', 3, 3), ('S04', 2, 4), ('S08', 2, 5)])
def test_full_delivery_and_pickup_cover_reuses_boxes(name, k, pool):
    parent = _case(name)
    counts = tuple(parent.batch_count_candidates)
    plans = list(_valid_starts(parent, k))
    best = min(plans, key=lambda r: r['info']['objective'])
    assert best['container_pool_size'] == pool
    if name == 'S08':
        # Several schedules tie. Check the partial return even when the
        # evaluator encounters a full first-wave return at the same cost.
        def first_wave(plan):
            events = [e for t in plan['e1_trips'] if t['batch_id'] == plan['batches'][0]['id']
                      for e in t['events']]
            return tuple(sum(e['quantity'] for e in events if e['kind'] == k) for k in ('d', 'p'))

        assert (4, 2) in {first_wave(plan) for plan in plans
                          if plan['info']['objective'] == pytest.approx(best['info']['objective'])}
    assert tuple(parent.batch_count_candidates) == counts


@pytest.mark.parametrize('hub', [1, 2, 3, 4, 5])
def test_paid_work_can_return_to_base_between_delivery_and_pickup(hub):
    cfg, fleet = load_routing_case(f'data/jakarta/small/CS{hub}_007.csv', model=5, use_pool_config=False)
    parent = load_instance({**cfg, 'economic_config': 'data/jakarta/economic.json'}, fleet)
    assert parent.cost_profile.rates['e2_work_cost_per_minute'] > 0
    starts = list(_valid_starts(parent, 1))
    assert starts
    for plan in starts:
        for trip in plan['e1_trips'] + plan['e2_trips']:
            assert len({event['kind'] for event in trip['events']}) == 1
        assert plan['audit']['cost']['total'] == pytest.approx(plan['info']['objective'])


def test_respects_decision_grid_deadline_and_single_batch():
    parent = _case('S03', 60)
    assert list(wave_seeds(parent.for_count(1), inf)) == []
    assert list(wave_seeds(parent.for_count(2), 0.0)) == []
    assert list(_valid_starts(parent, 2))
