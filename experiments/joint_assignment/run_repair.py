"""Run V9 on the frozen development panel. Only admit work before starting its clock."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import os
from pathlib import Path
from time import perf_counter, process_time, sleep

import psutil

from tools.data.build_jakarta_v2 import rows
from . import repair_search, run_vans
from .gap_panel import caps, problem, read, require, route, sha, source, threads
from .run_vans import ARMS, V7, joint_key

V8 = V7.parent/'m6_vans_guarded_20261217'
EARLY = V7.parent/'m6_joint_vans_20261217'
LOCKS = {V8:'02adb489abce04a79071a88e686d8723c541f32fe8c0b9b0e875c026deb8292e',
         EARLY:'41ed32698fee5d9e7802e078a77422892e3f15974dc4e72324d7f623012c016b'}
MAX_WAIT = 60.
WORKERS = 3


def plan():
    previous = run_vans.plan()
    for root,code in LOCKS.items():
        manifest = root/'evidence/files.json'
        require(sha(manifest)==code,manifest)
        files = read(manifest)
        for name in ('plan.json','audit/runs.csv','audit/comparisons.csv','audit/pairs.csv'):
            require(sha(root/name)==files[name],root/name)
        require(read(root/'plan.json')==previous,root)
    jobs = [j for j in previous['tasks'] if j['policy']=='joint']
    pairs = rows(V8/'audit/pairs.csv')
    focus = [r['key'] for r in pairs if all(r[a+'_vs_v7']=='loss' for a in ARMS)]
    early = [r for r in rows(EARLY/'audit/runs.csv') if int(r['cutoff'])]
    affected = sorted({joint_key(r) for r in early})
    require(len(early)==29 and len(affected)==21 and len(focus)==15 and
            len(pairs)==len(jobs)==280 and {j['key'] for j in jobs}=={r['key'] for r in pairs}
            and previous['workers']==WORKERS,'V8 panels')
    return dict(source={n:source(n) for n in ('run_repair','repair_search','repair_pairs')},
                references={p.name:code for p,code in LOCKS.items()},tasks=jobs,
                focus=focus,affected=affected,six=previous['targets'],prior=previous['focus'],
                workers=WORKERS,arms=list(ARMS),seconds=previous['seconds'],iterations=previous['iterations'],
                seed=previous['seed'],depth=repair_search.DEPTH,margin=repair_search.MARGIN,
                max_wait=MAX_WAIT,order='joint only, forward then reverse, no queued jobs between waves')


def capacity(load,busy,cores,slow):
    """Check long and short windows. Treat stale CPU counters as unavailable."""
    if busy is None or busy>=65 or load>=1.25*cores:
        return 0
    if slow or busy>=52 or load>=cores:
        return 1
    if busy>=42 or load>=.875*cores:
        return 2
    return WORKERS


def pressure():
    start = perf_counter()
    first = psutil.cpu_times()
    busy = None
    while perf_counter()-start<2.:
        sleep(.12)
        last = psutil.cpu_times()
        total = sum(last)-sum(first)
        if total>0 and perf_counter()-start>=.30:
            busy = 100.*(1.-(last.idle-first.idle)/total)
            break
    return dict(load=os.getloadavg()[0],busy=busy,cores=os.cpu_count() or 1)


def admit(slow,probe=pressure,clock=perf_counter,pause=sleep):
    start = clock()
    readings = []
    while True:
        sample = probe()
        slots = capacity(**sample,slow=slow)
        elapsed = clock()-start
        readings.append(dict(sample,slots=slots,elapsed=elapsed))
        if slots or elapsed>=MAX_WAIT:
            return dict(slow=slow,readings=readings,wait=elapsed,slots=slots)
        pause(min(1.,MAX_WAIT-elapsed))


def solve(root,arm,j):
    path = route(root,arm,j)
    require(not path.exists(),path)
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    start = process_time()
    rec = repair_search.schedule(p)
    cpu = process_time()-start
    caps.save(path,dict(job=j,arm=arm,cpu=cpu,**rec))
    return dict(key=j['key'],wall=rec['wall'],cpu=cpu,cutoff=rec['cutoff'])


def slowed(results):
    return any(r['wall']>3.6 or r['wall']>1.5*r['cpu'] or r['cutoff'] for r in results)


def sequence(cfg,arm):
    return cfg['tasks'] if arm=='forward' else cfg['tasks'][::-1]


def run(root,resume=False):
    cfg = plan()
    threads()
    logs = root/'admission'
    if resume:
        require(read(root/'plan.json')==cfg,'Plan changed')
        prior = sorted(logs.glob('*.json'))
        require(prior and not read(prior[-1])['slots'],'Resume only after deferred admission')
    else:
        root.mkdir(parents=True,exist_ok=False)
        caps.save(root/'plan.json',cfg)
        logs.mkdir()
        for arm in ARMS:
            (root/arm/'routes').mkdir(parents=True)
    index = len(list(logs.glob('*.json')))
    slow = resume
    with ProcessPoolExecutor(max_workers=WORKERS) as pool:
        for arm in ARMS:
            todo = [j for j in sequence(cfg,arm) if not route(root,arm,j).exists()]
            while todo:
                start = perf_counter()
                if index:
                    sleep(1.5 if slow else .3)
                gate = admit(slow)
                tick = perf_counter()
                batch = todo[:gate['slots']]
                pending = [pool.submit(solve,root,arm,j) for j in batch]
                results = [f.result() for f in pending]
                log = dict(gate,arm=arm,results=results,next_key=todo[0]['key'],idle=tick-start,
                           elapsed=perf_counter()-tick,resumed=resume)
                caps.save(logs/f'{index:04}.json',log)
                if not batch:
                    print('Deferred. Resume this directory after pressure subsides.',flush=True)
                    return False
                slow = slowed(results)
                resume = False
                del todo[:len(batch)]
                index += 1
                if index%5==0 or not todo or slow:
                    print(index,arm,len(todo),'remaining',round(log['elapsed'],2),'s',len(batch),'workers',
                          'cuts',sum(r['cutoff'] for r in results),'load',round(gate['readings'][-1]['load'],2),
                          'idle',round(log['idle'],2),flush=True)
    return True


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    if not run(args.root,args.resume):
        raise SystemExit(2)
