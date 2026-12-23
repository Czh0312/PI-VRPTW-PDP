"""V9 regression tests for load gating, deterministic repair and physical replay."""
from collections import Counter
from math import inf
from time import perf_counter, process_time

import pytest

from experiments.joint_assignment import audit_repair as audit, repair_search as solver, run_repair as runner
from experiments.joint_assignment import repair_pairs, probe_repair
from experiments.joint_assignment.gap_panel import problem, read, route
from experiments.joint_assignment.van_screen import relevant
from models.common.cycle.assignment import input_assignment

V9 = runner.V8.parent/'m6_joint_repair_20261217'
LARGEST = 'mixed_CS3_050_R03_30_joint'


@pytest.fixture(scope='module')
def cfg():
    return runner.plan()


def job(cfg,key=LARGEST):
    return next(j for j in cfg['tasks'] if j['key']==key)


def test_no_holdout_or_locked_solution_in_search_plan(cfg):
    assert len(cfg['tasks'])==280 and len(cfg['affected'])==21 and len(cfg['focus'])==15
    assert {j['policy'] for j in cfg['tasks']}=={'joint'}
    assert all(j['case'][-2:]<='07' and j['seconds']==6. and j['orders']==50 for j in cfg['tasks'])
    assert cfg['workers']==3 and cfg['seed']==42
    assert LARGEST in cfg['focus']
    assert read(V9/'plan.json')==cfg


def test_largest_gap_is_invisible_at_old_depth(cfg):
    j = job(cfg)
    old,base = (read(route(root,'forward',j))['result'] for root in (runner.V7,runner.V8))
    assert old['assignment']==base['assignment']
    assert base['info']['objective']-old['info']['objective']==pytest.approx(6.855974)
    trial = {(s['template'],s['depth']):s for s in probe_repair.depth_probe(j,old,base)}
    assert all(r['feasible']==0 for (_,depth),r in trial.items() if depth==16)
    assert trial['v7_reference_only',48]['rank']==24
    assert trial['v8_final',48]['rank']==43
    within = trial['within',48]
    assert within['rank']==27 and within['feasible']==4 and within['pool']==30
    assert within['trucks']==5 and within['after_queue']==pytest.approx(old['info']['objective'])


def test_single_clock_rebuild_then_partner_change(cfg):
    j = job(cfg)
    p = problem(j)
    q = p.with_options(free_assignment=True,pool_max=j['cap'])
    start = process_time()
    rec = solver.schedule(q)
    row,loads = audit.check_run(dict(rec,arm='forward',job=j,cpu=process_time()-start),j,'forward',p)
    assert not row['cutoff'] and not row['late'] and row['wall']>row['prefix_wall']
    assert row['iterations']>row['prefix_work'] and row['prefix_id']==read(route(runner.V8,'forward',j))['final_id']
    assert len(loads)==5 and row['pool']==30 and row['vans']==32
    assert sum(t['empties'] for t in loads)==sum(t['outbound'] for t in loads)==60
    assert row['rebuild']==pytest.approx(100.402555) and row['objective']==pytest.approx(99.99455)
    assert rec['final_id']==read(route(V9,'forward',j))['final_id']


def test_exhaustion_cannot_restore_a_fresh_clock(cfg):
    j = job(cfg)
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    base = read(route(runner.V8,'forward',j))['result']
    now = perf_counter()
    q,r,history,stages,counts = solver.refine(p,base,now,now)
    assert r is base and not history and not counts['evaluated'] and all(s['cutoff'] for s in stages)
    assert input_assignment(q)==base['assignment']
    base['info']['iterations'] = cfg['iterations']
    assert solver.refine(p,base,now,inf)[-1]['evaluated']==0


@pytest.mark.parametrize('key',['strict_CS5_050_R07_25_joint','mixed_CS4_050_R07_60_joint'])
def test_partner_repair_replays_both_custody_transfers(cfg,key):
    j = job(cfg,key)
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    base = read(route(runner.V8,'forward',j))['result']
    q = p.assigned(base['assignment'])
    scores = []
    counts,visits = Counter(),{}
    for fixed,state in repair_pairs.moves(solver.Planner(p),q,base,inf,counts,100000):
        mapping = input_assignment(fixed)
        moved = [o for o in p.orders if mapping[o.customer]!=base['assignment'][o.customer]]
        assert len(moved)==2 and all(o.count==1 for o in moved)
        assert Counter(mapping.values())==Counter(base['assignment'].values())
        v = relevant(fixed,state,None,visits,counts,100000,inf)
        if v:
            r = dict(v['result'],assignment=mapping)
            scores.append(audit.measure(p,r,j,True)['objective'])
    assert counts['partner_trials']<=40
    assert min(scores)<read(route(runner.V7,'forward',j))['result']['info']['objective']


@pytest.mark.parametrize('field',['prefix','counts','cutoff','final_id','wall','snapshot','assignment','history'])
def test_independent_replay_rejects_tampering(cfg,field):
    j = job(cfg)
    r = read(route(V9,'forward',j))
    if field=='prefix':
        r['prefix']['wall'] = 0
    elif field=='counts':
        r['counts']['partner_trials'] += 1
    elif field=='snapshot':
        r['stages'][0]['snapshot'] = None
    elif field=='assignment':
        r['result']['assignment'].clear()
    elif field=='history':
        r['result']['info']['incumbent_history'][-1]['seconds'] = 0
    elif field=='cutoff':
        r['cutoff'] = True
    else:
        r[field] = 0
    with pytest.raises(ValueError):
        audit.check_run(r,j,'forward',problem(j))


@pytest.mark.parametrize('load,busy,slow,slots',[
    (10,10,False,0),(3,65,False,0),(3,None,False,0),(3,52,False,1),
    (8,20,False,1),(7,20,False,2),(6,42,False,2),(6,20,True,1),(6,20,False,3)])
def test_admission_bounds(load,busy,slow,slots):
    assert runner.capacity(load,busy,8,slow)==slots


def test_overload_has_no_forced_launch_or_busy_loop():
    demo = {r['scenario']:r for r in probe_repair.pressure_trace()}
    assert demo['sustained']['simulated_seconds']==60
    assert demo['sustained']['slots']==0 and demo['resume']['slots']==1
    assert demo['burst']['simulated_seconds']==4 and demo['burst']['slots']==2


def test_deferred_batch_resumes_in_order_without_reusing_work(tmp_path,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    root = tmp_path/'deferred'
    config = dict(tasks=[dict(key=k) for k in ('a','b','c')])
    monkeypatch.setattr(runner,'plan',lambda:config)
    monkeypatch.setattr(runner,'threads',lambda:None)
    monkeypatch.setattr(runner,'ProcessPoolExecutor',ThreadPoolExecutor)
    monkeypatch.setattr(runner,'sleep',lambda _:None)
    runs = []
    def solve(folder,arm,j):
        r = dict(key=j['key'],wall=.001,cpu=.001,cutoff=False)
        runner.caps.save(route(folder,arm,j),r)
        runs.append(dict(r,arm=arm))
        return r
    monkeypatch.setattr(runner,'solve',solve)
    admit = runner.admit
    calls = []
    def admission(slow):
        calls.append(slow)
        t = [0.]
        def pause(delta):
            t[0] += delta
        def probe():
            pause(.1)
            return dict(cores=8,load=12 if len(calls)==2 else 4,busy=20.)
        return admit(slow,probe,lambda:t[0],pause)
    monkeypatch.setattr(runner,'admit',admission)
    assert not runner.run(root)
    assert [r['arm'] for r in runs]==['forward']*3
    assert not list((root/'reverse/routes').iterdir())
    assert runner.run(root,resume=True)
    assert calls==[False,False,True,False] and len(runs)==6
    assert len({(r['key'],r['arm']) for r in runs})==6
    assert read(root/'admission/0001.json')['next_key']=='c'
    with pytest.raises(ValueError):
        runner.run(root,resume=True)


def test_high_reading_cannot_be_declared_safe():
    s = dict(load=12,busy=10,cores=8,slots=3,elapsed=.5)
    with pytest.raises(ValueError):
        audit.check_gate(dict(slots=3,slow=False,readings=[s],wait=.5,idle=.5))


def test_all_fifteen_and_timing_risk_set(cfg):
    pairs = audit.rows(V9/'audit/pairs.csv')
    assert len(pairs)==280 and len({r['key'] for r in pairs})==280
    assert {r['key'] for r in pairs if r['focus']=='1'}==set(cfg['focus'])
    assert {r['key'] for r in pairs if r['affected']=='1'}==set(cfg['affected'])
    assert all(r['same_final']==r['same_work']==r['same_cost']==r['prefix_match']=='1'
               and r['cutoff']==r['late']=='0' for r in pairs)
    for a in cfg['arms']:
        assert all(r[a+'_vs_v8']!='loss' for r in pairs)
        assert Counter(r[a+'_vs_v7'] for r in pairs if r['focus']=='1')=={'win':11,'tie':4}
