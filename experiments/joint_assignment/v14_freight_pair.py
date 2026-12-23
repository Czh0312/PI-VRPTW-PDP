"""Same-batch V13/V14 control comparison on the two interrupted freight jobs."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter, sleep

from . import (audit_v13, audit_v14, run_v12 as protocol, v12_search as base,
               v13_reclaim, v14_final, v14_pressure)
from .audit_gap import csv
from .audit_stable_freight import seal
from .gap_panel import caps, problem, read, require, source, threads
from .v13_search import bindings

VERSIONS = {'V13-reclaim': v13_reclaim, 'V14-final': v14_final}


def settings():
    experiments = []
    for arm, group, mode, delay, jobs in v14_pressure.order(v14_pressure.settings()):
        if group == 'freight':
            job, = [j for j in jobs if j['policy'] == 'sequential']
            experiments.append(dict(arm=arm, mode=mode, delay=delay, job=job))
    plans = {name: mod.settings() for name, mod in VERSIONS.items()}
    require(len(experiments) == 8 and all(plan['seconds'] == 6 and plan['freight_seconds'] == 3
            and plan['iterations'] == 100000 and plan['freight_iterations'] == 50000
            for plan in plans.values()), 'Paired budgets')
    return dict(experiments=experiments, workers=2, threads=1, history=audit_v14.DIGEST,
                versions={k: t['sources'] for k, t in plans.items()}, driver=source('v14_freight_pair'),
                tolerance=min(t['start_tolerance'] for t in plans.values()))


def worker(trial, lane, name):
    # Both versions enter supply from the same paid panel_search.freight clock.
    original, pauses = base.supply, []

    def charge(q, end, stats=None):
        if q.objective_mode == 'transport' and q.free_assignment:
            begin = perf_counter()
            if trial['delay']:
                sleep(trial['delay'])
            pauses.append(dict(begin=begin, resume=perf_counter(), stop=end))
        return original(q, end, stats)

    with bindings((base, 'supply', charge)):
        raw = VERSIONS[name].task(trial['job'], trial['arm'], lane)
    pause, = pauses
    return dict(raw, variant=name, pause=pause)


def lanes(trial):
    return tuple(VERSIONS) if trial['arm'] == 'forward' else tuple(reversed(VERSIONS))


def experiment(root):
    plan = settings()
    root.mkdir(parents=True, exist_ok=False)
    caps.save(root/'plan.json', plan)
    threads()
    ctx = protocol.mp.get_context('spawn')
    barrier = ctx.Barrier(2)
    with ExitStack() as stack:
        pools = [stack.enter_context(ProcessPoolExecutor(1, mp_context=ctx, initializer=protocol.initialise,
                                                        initargs=(barrier,))) for _ in range(2)]
        for i, trial in enumerate(plan['experiments']):
            folder = root/str(i)
            folder.mkdir()
            jobs = [(name, pools[lane].submit(worker, trial, lane, name))
                    for lane, name in enumerate(lanes(trial))]
            for name, job in jobs:
                caps.save(folder/(name+'.json'), job.result())


def replay(root, check):
    cfg = settings()
    require(cfg == read(root/'plan.json') and len(list(root.glob('[0-7]/*.json'))) == 16, root)
    versions = {k: m.settings() for k, m in VERSIONS.items()}
    full = audit_v14.history()[1]
    records = []
    for i, trial in enumerate(cfg['experiments']):
        arm, j, batch = trial['arm'], trial['job'], []
        reference = full['forward', j['key']]
        for lane, name in enumerate(lanes(trial)):
            raw = read(root/str(i)/(name+'.json'))
            log = raw['pause']
            audit = audit_v13 if name == 'V13-reclaim' else audit_v14
            r, f, _, _ = audit.examine(problem(j), j, arm, raw, versions[name])
            # The 3s subproblem leaves 150ms to export the assignment.
            t0 = log['stop']-2.85
            paused = log['resume']-log['begin']
            require(raw['variant'] == name and lane == r['lane'] and
                    raw['origin'] <= t0 <= log['begin'] <= log['resume'] <= t0+f['wall'] <= raw['end']
                    and paused+.001 >= trial['delay'] and paused+f['cpu'] <= f['wall']+.03, j['key'])
            batch.append(dict(arm=arm, key=j['key'], mode=trial['mode'], version=name, lane=lane,
                              pid=r['pid'], start=raw['begin'], end=raw['end'], delay=trial['delay'],
                              paused=paused, cpu=f['cpu'], freight=f['wall'], remaining=3-f['wall'],
                              steps=f['iterations'], freight_cut=f['cutoff'], price=f['cost'], wall=r['wall'],
                              cutoff=r['cutoff'], late=r['late'], cost=r['cost'],
                              same_work=int(reference['work_id'] == f['work_id']),
                              same_solution=int(reference['final_id'] == f['final_id'])))
        a, b = batch
        require(a['pid'] != b['pid'] and max(a['start'], b['start']) < min(a['end'], b['end'])
                and abs(a['start']-b['start']) <= cfg['tolerance'], i)
        records.extend(batch)
    seal(root, {'runs.csv': csv(records)}, ('v14_freight_pair', 'v14_pressure', *audit_v14.MODULES), check)
    for t in records:
        print(t['key'], t['arm'], t['mode'], t['version'], round(t['freight'], 4),
              round(t['cpu'], 4), t['steps'], t['cutoff'], t['same_solution'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not args.check:
        experiment(args.root)
    replay(args.root, args.check)
