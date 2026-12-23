"""Post-hoc feasibility probe on all 140 nearest, ordinary 20-order tasks.

The probe cannot access V1, V5 trip lists or freight assignments. It is a
diagnostic, outside the timed score, and never supplies a solution to V5.
"""
from collections import Counter
from itertools import islice
from math import inf

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.routing.model_6.alns.construction import initial_states
from .stable_seed import identity
from .strict_experiment import instance, require
from .verify_strict import trace
from .wash_schedule import retime


def probe(j):
    require((j['scenario'],j['orders'],j['policy'])==('strict',20,'fixed'),j['key'])
    q = instance(j).with_options(pool_max=j['cap'],free_assignment=False)
    stats = Counter()
    row = dict(key=j['key'],case=j['case'],pct=j['labels'][0],attempts=0,found=0)
    for state in islice(initial_states(q),12):
        row['attempts'] += 1
        value = retime(q,state,100000,inf,stats)
        if value is None:
            continue
        r = value['result']
        a = audit_solution(q,r,repeat=True)
        require(a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles']==2 and
                a['minimum_pool_for_schedule']==r['container_pool_size']<=j['cap'] and
                r.get('assignment',input_assignment(q))==input_assignment(q) and
                len(trace(q,r,j['key']))==20,j['key'])
        row.update(found=1,objective=a['objective'],pool=r['container_pool_size'],solution=identity(r,q))
        break
    return row


def diagnose(tasks,runs):
    by = {(r['key'],r['repeat']):r for r in runs}
    jobs = [j for j in tasks if (j['scenario'],j['orders'],j['policy'])==('strict',20,'fixed')]
    require(len(jobs)==140,'Expected all 35 cases and four caps')
    for j in jobs:
        row = probe(j)
        for rep in (1,2):
            run = by[j['key'],rep]
            row[f'v5_initial_{rep}'] = run['initial_feasible']
            row[f'v5_final_{rep}'] = run['final_replay']
        yield row
