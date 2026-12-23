"""Rotation of the same physical boxes, on the same nearest-site clock."""
from collections import Counter
from itertools import permutations
from time import perf_counter

import pytest

from experiments.joint_assignment import audit_nearest_refine as audit, nearest_refine as engine
from experiments.joint_assignment.gap_panel import problem, read, route, sha
from models.routing.model_6.alns.state import route_distance
from tools.data.build_jakarta_v2 import rows

ROOT = engine.PREVIOUS.parent/'m6_nearest_refine_20261218'
TWO = 'strict_CS1_020_R04_16_fixed'
THREE = 'strict_CS4_020_R04_10_fixed'


@pytest.fixture(scope='module')
def cfg():
    return engine.plan()


def sample(cfg, key):
    j = next(j for j in cfg['tasks'] if j['key'] == key)
    p = problem(j)
    old = next(t for t in rows(engine.PREVIOUS/'audit/pairs.csv') if t['key'] == key)
    history = read(audit.audit_acceptance.BASE/'routes'/(key+'.json'))['result']
    return j, p, old, history


def test_directed_truck_length_matches_enumeration(cfg):
    j, p, _, _ = sample(cfg, TWO)
    q = p.with_options(pool_max=j['cap'], free_assignment=False)
    truck = engine.search.trips(q)
    ids = [o.id for o in q.orders]
    sites = {o.id: o.satellite for o in q.orders}
    for a, b in ((ids[:6], ids[:3]), (ids[-3:], ids[3:10])):
        km, r = truck(a, b)
        first = set(map(sites.get, a))
        last = set(map(sites.get, b))
        def distance(stops):
            path = (q.depot,)+stops+(q.depot,)
            return sum(q.distance(u, v) for u, v in zip(path, path[1:]))
        expected = min(distance(x+y) for x in permutations(first) for y in permutations(last))
        assert abs(route_distance(q, r)-km) < 1e-6 and abs(km-expected) < 1e-6


def test_whole_orders_available_before_pickup(cfg):
    j, p, _, _ = sample(cfg, THREE)
    q = p.with_options(pool_max=j['cap'], free_assignment=False)
    for shape in engine.search.sizes(q):
        stream = engine.search.plans(q, shape, perf_counter()+5)
        loads, sweeps = next(stream)
        issued, pending = set(), set()
        for units, load, sweep in zip(shape, loads, sweeps, strict=True):
            assert q.boxes(load) == units and not issued & load
            issued.update(load)
            pending.update(load)
            assert sweep <= pending
            pending.difference_update(sweep)
        assert not pending and issued == {o.id for o in q.orders}


@pytest.mark.parametrize('key,expected', [(TWO, '16+4'), (THREE, '10+6+4')])
def test_recompute_without_archive_or_per_case_overrides(cfg, key, expected, monkeypatch):
    j, p, prior, historical = sample(cfg, key)
    def forbid(*args, **kwargs):
        pytest.fail('Never consult a benchmark or a historical solution during search')
    monkeypatch.setattr(engine, 'read', forbid)
    monkeypatch.setattr(engine, 'previous', forbid)
    candidate = engine.schedule(p.with_options(free_assignment=True, pool_max=j['cap']))
    row = audit.check(dict(candidate, job=j, arm='forward'), j, 'forward', p, cfg, prior, historical)
    assert row['prefix_match'] and row['choice'] == expected
    assert row['cost'] < row['v1'] < row['prefix_cost'] and row['wall'] < 6


@pytest.mark.parametrize('bad', ['plan', 'effort', 'price', 'time', 'route', 'claim'])
def test_damaged_summary_is_rejected(cfg, bad):
    j, p, prior, hist = sample(cfg, TWO)
    rec = read(route(ROOT, 'forward', j))
    if bad == 'plan':
        rec['shapes'][0]['shape'].reverse()
    elif bad == 'effort':
        rec['result']['info']['iterations'] -= 1
    elif bad == 'price':
        rec['shapes'][0]['best'] -= 1
    elif bad == 'time':
        rec['search_seconds'] = 5.5
    elif bad == 'route':
        rec['result']['assignment'].popitem()
    else:
        rec['cutoff'] = True
    with pytest.raises(ValueError):
        audit.check(rec, j, 'forward', p, cfg, prior, hist)


def test_panel_reproduces_both_arms_and_eliminates_the_five_losses(cfg):
    assert read(ROOT/'plan.json') == cfg
    assert cfg['workers'] == 3 and cfg['seconds'] == 6 and cfg['seed'] == 42
    assert read(ROOT/'audit/stability.json')['accepted']
    pairs = rows(ROOT/'audit/pairs.csv')
    assert len(pairs) == 140 and all(t['same_work_id'] == t['same_final_id'] == '1' for t in pairs)
    for a in cfg['arms']:
        assert Counter(t[a+'_vs_v1'] for t in pairs) == {'win': 107, 'tie': 33}
        assert Counter(t[a+'_result'] for t in pairs) == {'win': 70, 'tie': 70}
        focus = [r for r in rows(ROOT/'audit/focus.csv') if r['arm'] == a]
        assert len(focus) == 5 and all(r['vs_v1'] == r['result'] == 'win' for r in focus)
    for name, digest in read(ROOT/'evidence/files.json').items():
        assert sha(ROOT/name) == digest
