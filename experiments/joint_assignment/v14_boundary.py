"""Isolate the terminal allowance with a fixed late resumption, outside the formal panel."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from time import perf_counter, sleep

from . import audit_v13, audit_v14 as audit, run_v12 as protocol, run_v14 as run, v14_search as solver
from .audit_gap import csv
from .audit_stable_freight import seal
from .gap_panel import caps, problem, read, require, sha, source, threads

VARIANTS = ('original_reserve', 'extra_final')


def settings():
    interrupted, = [r for r in audit.verified(audit.DELAY, audit.DELAY_DIGEST, 'audit/runs.csv')
                    if int(r['cutoff'])]
    cfg = run.settings()
    task, = [j for j in cfg['tasks'] if j['key'] == interrupted['key']]
    name = f"{interrupted['mode']}/{interrupted['arm']}/routes/{task['key']}.json"
    path = audit.DELAY/name
    require(sha(path) == read(audit.DELAY/'evidence/files.json')[name], path)
    old = read(path)
    first = next(t for t in old['protection'] if t['stage'] == 'polish')
    target = first['end']-old['origin']
    require(first['cutoff'] and 5.55 < target < 5.70, 'Historical cutoff')
    return dict(cfg, tasks=[task], workers=2, variants=list(VARIANTS), target=target,
                historical=audit.DELAY_DIGEST, driver=source('v14_boundary'))


def worker(job, arm, lane, name, target):
    guard, polish = solver.original_guard, solver.search.v11_pairs.polish
    log = {}
    extra = solver.TAIL if name == 'extra_final' else 0.
    margin = solver.EXPORT+solver.TAIL-extra

    @contextmanager
    def anchor(policy, events, deadline):
        log['origin'] = deadline+margin-job['seconds']
        with guard(policy, events, deadline):
            yield

    def hold(*args, **kwargs):
        if 'begin' not in log:
            log['begin'] = perf_counter()
            sleep(max(0., log['origin']+target-log['begin']))
            log['resume'] = perf_counter()
        return polish(*args, **kwargs)

    with solver.search.bindings((solver, 'original_guard', anchor), (solver, 'TAIL', extra),
                                (solver, 'EXPORT', margin), (solver.search.v11_pairs, 'polish', hold)):
        raw = run.task(job, arm, lane)
    return dict(raw, boundary=log, variant=name)


def experiment(root):
    cfg = settings()
    root.mkdir(parents=True, exist_ok=False)
    caps.save(root/'plan.json', cfg)
    threads()
    ctx = protocol.mp.get_context('spawn')
    barrier = ctx.Barrier(2)
    with ExitStack() as stack:
        pools = [stack.enter_context(ProcessPoolExecutor(1, mp_context=ctx, initializer=protocol.initialise,
                                                        initargs=(barrier,))) for _ in range(2)]
        for arm in protocol.ARMS:
            names = VARIANTS if arm == 'forward' else VARIANTS[::-1]
            jobs = [pool.submit(worker, cfg['tasks'][0], arm, i, name, cfg['target'])
                    for i, (pool, name) in enumerate(zip(pools, names))]
            (root/arm).mkdir()
            for name, job in zip(names, jobs):
                caps.save(root/arm/(name+'.json'), job.result())


def replay(root, check=False):
    cfg = settings()
    job, = cfg['tasks']
    require(cfg == read(root/'plan.json'), root)
    baseline = dict(cfg, margin=.3, reserves=dict(cfg['reserves'], export=.3, final_only=0.))
    reference = audit.history()[0]['forward', job['key']]
    data = []
    for arm in protocol.ARMS:
        batch, seeds = [], []
        for name in VARIANTS:
            raw = read(root/arm/(name+'.json'))
            log = raw['boundary']
            require(raw['variant'] == name and abs(log['origin']-raw['origin']) < 1e-6, name)
            if name == 'original_reserve':
                row, _, spans, trials = audit_v13.examine(problem(job), job, arm, raw, baseline)
            else:
                row, _, spans, trials = audit.examine(problem(job), job, arm, raw, cfg)
            seeds.append([t['before'] for t in trials])
            first = next(t for t in spans if t['stage'] == 'polish')
            resume = log['resume']-log['origin']
            require(first['start'] <= log['begin']-log['origin'] <= resume <= first['end']+.00001 and
                    resume+.001 >= cfg['target'] and log['resume']-log['begin']+row['cpu'] <= row['wall']+.03, name)
            batch.append(dict(arm=arm, variant=name, lane=raw['lane'], pid=raw['pid'], start=raw['begin'],
                              end=raw['end'], resume=resume, wait=log['resume']-log['begin'], deadline=first['limit'],
                              first_end=first['end'], first_steps=raw['core']['candidates'][0]['counts'].get('evaluated', 0),
                              stage=trials[0]['stages'], cost=row['cost'], wall=row['wall'], iterations=row['iterations'],
                              cutoff=row['cutoff'], late=row['late'], protected=row['protected'],
                              full_match=int(row['final_id'] == reference['final_id'])))
        require(seeds[0] == seeds[1] and len({t['pid'] for t in batch}) == 2 and
                [r['lane'] for r in batch] == ([0, 1] if arm == 'forward' else [1, 0]) and
                abs(batch[0]['start']-batch[1]['start']) <= cfg['start_tolerance'] and
                max(t['start'] for t in batch) < min(t['end'] for t in batch), arm)
        data.extend(batch)
    seal(root, {'runs.csv': csv(data)}, ('v14_boundary', *audit.MODULES), check)
    for t in data:
        print(t['arm'], t['variant'], t['resume'], t['iterations'], t['cost'], t['stage'], t['cutoff'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not args.check:
        experiment(args.root)
    replay(args.root, args.check)
