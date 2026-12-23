"""Run both V8 scheduling policies twice on the fixed V7 development panel."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from time import perf_counter, sleep

from tools.data.build_jakarta_v2 import rows
from . import run_routes, van_dispatch
from .gap_panel import caps, check_first, problem, read, require, route, sha, source, threads
from .run_routes import ARMS, BASE

# Worker admission is separate from the solver clock. Use the same batch size
# in both directions, with no pausing or reallocation inside an instance.
BATCH = 12
PAUSE = 2.5
V7 = BASE.parent/'m6_joint_routes_20261217'
GUARD = BASE.parent/'m6_routes_guard_20261217'
LOCKS = {V7:'5cebfdb3a8f48fd752d5d2a7f80d0d6e6c1d57d45e162fc6eaa6e128d8c00310',
         GUARD:'88535a8101b907906a4eac3616406155bfea7fd2ecdc64ccbda25192018c7707'}


def plan():
    previous = run_routes.plan()
    for root,code in LOCKS.items():
        manifest = root/'evidence/files.json'
        require(sha(manifest)==code,manifest)
        files = read(manifest)
        for name in (['plan.json','audit/locked.csv','audit/runs.csv'] if root==V7 else ['plan.json']):
            require(sha(root/name)==files[name],root/name)
    require(read(V7/'plan.json')==previous,'V7 release drift')
    focus = previous['focus']
    locked = rows(V7/'audit/locked.csv')
    losses = {(r['key'],r['arm']) for r in locked if r['result']=='loss'}
    targets = [k for k in focus if all((k,a) in losses for a in ARMS)]
    risk = read(GUARD/'plan.json')['reasons']
    require(len(locked)==74 and {(r['key'],r['arm']) for r in locked}=={(k,a) for k in focus for a in ARMS}
            and len(targets)==6 and len(risk)==86 and set(focus)<=set(risk),'V7 groups')
    jobs = read(BASE/'plan.json')['tasks']
    paired = {j['key']:j for j in jobs}
    require(len(paired)==len(jobs)==560 and all(paired[j['key']]==j and
            j['key'].removesuffix('joint')+'sequential' in paired for j in previous['tasks']),'Policy pairs')
    return dict(source={n:source(n) for n in ('run_vans','van_queue','van_screen','van_dispatch')},
                references={p.name:code for p,code in LOCKS.items()},tasks=jobs,
                focus=focus,targets=targets,risk=sorted(risk),arms=list(ARMS),workers=previous['workers'],
                seed=previous['seed'],seconds=previous['seconds'],iterations=previous['iterations'],
                margin=van_dispatch.MARGIN,batch=BATCH,pause=PAUSE,quota=dict(
                    patterns=van_dispatch.PATTERNS,supply=van_dispatch.SUPPLY_KEEP,
                    assignments=van_dispatch.KEEP,pairs=van_dispatch.PAIR_KEEP),
                order='targets, remainder of 37, rest. Reverse each block in a fresh pool')


def joint_key(j):
    return j['key'].removesuffix('sequential')+'joint' if j['policy']=='sequential' else j['key']


def solve(root,arm,j,code):
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    first = check_first(caps.first_path(BASE,j),j,code) if j['policy']=='sequential' else None
    rec = van_dispatch.schedule(p,first)
    path = route(root,arm,j)
    require(not path.exists(),path)
    caps.save(path,dict(job=j,arm=arm,first_sha256=code,**rec))
    return rec['wall'],rec['cutoff']


def run(root,resume):
    config = plan()
    if resume:
        require(read(root/'plan.json')==config,'Plan changed')
    else:
        root.mkdir(parents=True,exist_ok=False)
        caps.save(root/'plan.json',config)
    files = read(BASE/'evidence/files.json')
    threads()
    done = set()
    timing = root/'batches'
    timing.mkdir(exist_ok=resume)
    for cohort in (config['targets'],config['focus'],[joint_key(j) for j in config['tasks']]):
        block = set(cohort)-done
        done.update(block)
        jobs = [j for j in config['tasks'] if joint_key(j) in block]
        for arm in ARMS:
            (root/arm/'routes').mkdir(parents=True,exist_ok=True)
            sequence = jobs if arm=='forward' else jobs[::-1]
            wall = []
            cuts = 0
            with ProcessPoolExecutor(max_workers=config['workers']) as pool:
                for offset in range(0,len(sequence),BATCH):
                    batch = sequence[offset:offset+BATCH]
                    log = timing/f'{len(block)}_{arm}_{offset:03}.json'
                    keys = [j['key'] for j in batch]
                    if resume and log.exists():
                        require(read(log)['keys']==keys and all(route(root,arm,j).exists() for j in batch),log)
                        continue
                    pending,existing = [],[]
                    start = perf_counter()
                    for j in batch:
                        path = route(root,arm,j)
                        if path.exists():
                            require(resume and read(path)['job']==j and read(path)['arm']==arm,path)
                            existing.append(j['key'])
                            continue
                        paid = j['policy']=='sequential'
                        code = files[caps.first_path(Path(),j).as_posix()] if paid else None
                        pending.append(pool.submit(solve,root,arm,j,code))
                    for f in as_completed(pending):
                        t,c = f.result()
                        wall.append(t)
                        cuts += c
                    elapsed = perf_counter()-start
                    last = offset+len(batch)==len(sequence)
                    if not last:
                        sleep(PAUSE)
                    wait = perf_counter()-start-elapsed
                    caps.save(log,dict(keys=keys,elapsed=elapsed,idle=wait,resumed=existing))
                    if len(wall)%60==0 or last:
                        print(arm,len(wall),len(sequence),'max',round(max(wall),4),'cutoffs',cuts,
                              'late',sum(t>config['seconds'] for t in wall),flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.root,args.resume)
