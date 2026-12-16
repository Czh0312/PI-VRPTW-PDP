"""Tight R01 comparison on the sealed V2 task list, never reading archived final solutions."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
import os

from . import compare_dispatch as old, dispatch_v3 as solver
from .compare_dispatch import BASE, SECONDS, SEED, caps, check_first, digest, instance, read, require, sha

PREVIOUS = BASE.parent/'m6_strict_v2_20261216'
LOCKS = {
    'plan.json':'e1b97a654b770e601ae4f57e091c32124078b88b99401c2a0c58024c306cd978',
    'evidence/files.json':'732d52c9914ced9e6469226957c9d1d9c95e2391cb86da6207188b81c15f10df',
    'evidence/modules.json':'89a59010fd3496c00f2cb86f5096b5e161ed6721fbdd2998823a82a76952c2e5',
}


def source(name):
    return digest(Path(__file__).with_name(name+'.py').read_text(encoding='utf8').encode())


def panel(arm,j):
    return arm in ('v2','v3') or j['orders']==50


def plan():
    for rel,code in LOCKS.items():
        require(sha(PREVIOUS/rel)==code,rel)
    for name,code in read(PREVIOUS/'evidence/modules.json').items():
        require(source(name)==code,name)
    prior = old.plan()
    require(prior==read(PREVIOUS/'plan.json'),'Changed V2 settings')
    jobs = [j for j in prior['tasks'] if j['scenario']=='tight']
    first = {n:h for n,h in prior['first'].items() if n.startswith('transport/tight_')}
    require(len(first)==15 and len(jobs)==120 and Counter(j['orders'] for j in jobs)=={7:40,20:40,50:40}
            and all(j['case'].endswith('_R01') and j['seed']==SEED==42 and j['seconds']==SECONDS==6
                    for j in jobs),'Development contract')
    names = ('compare_reuse','dispatch_v3','return_waves','wash_schedule')
    return dict(reference=LOCKS,source={n:source(n) for n in names},seed=SEED,seconds=SECONDS,
                iterations=prior['iterations'],workers=prior['workers'],threads=1,first=first,tasks=jobs,
                arms={arm:[j['key'] for j in jobs if panel(arm,j)] for arm in solver.ARMS})


def solve(root,arm,j,code):
    problem = instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    first = check_first(caps.first_path(root,j),j,code) if j['policy']=='sequential' else None
    record = solver.schedule(problem,j['policy'],first,arm)
    if first:
        record['first_sha256'] = code
    info = record['result']['info']
    require(info['seed']==SEED and info['objective_mode']=='total_cost' and info['pool_max']==j['cap']
            and info['free_assignment']==(j['policy']=='joint'),j['key'])
    dest = root/'routes'/(j['key']+'.json')
    require(not dest.exists(),dest)
    caps.save(dest,dict(job=j,arm=arm,**record))
    return info['status']


def run(folder,resume):
    spec = plan()
    if resume:
        require(read(folder/'plan.json')==spec,'Task list or source changed')
    else:
        folder.mkdir(parents=True,exist_ok=False)
        caps.save(folder/'plan.json',spec)
    for arm in solver.ARMS:
        root = folder/arm
        for name in ('transport','routes'):
            (root/name).mkdir(parents=True,exist_ok=resume)
        for rel,code in spec['first'].items():
            if arm not in ('v2','v3') and '_050_' not in rel:
                continue
            path = root/rel
            if not path.exists():
                with path.open('xb') as dest:
                    dest.write((BASE/rel).read_bytes())
            require(sha(path)==code,path)
    for k in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
        os.environ[k]='1'
    with ProcessPoolExecutor(max_workers=spec['workers']) as pool:
        for size in (50,20,7):
            futures = []
            for i,j in enumerate(x for x in spec['tasks'] if x['orders']==size):
                arms = [a for a in solver.ARMS if panel(a,j)]
                k = i % len(arms)
                for arm in arms[k:]+arms[:k]:
                    path = folder/arm/'routes'/(j['key']+'.json')
                    if path.exists():
                        rec = read(path)
                        require(resume and rec['job']==j and rec['arm']==arm,path)
                        continue
                    rel = caps.first_path(BASE,j).relative_to(BASE).as_posix()
                    futures.append(pool.submit(solve,folder/arm,arm,j,spec['first'][rel]))
            print(size,'orders',len(futures),'jobs',flush=True)
            counts = Counter()
            for i,f in enumerate(as_completed(futures),1):
                counts[f.result()] += 1
                if i%40==0 or i==len(futures):
                    print(size,i,dict(counts),flush=True)


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('folder',type=Path)
    cli.add_argument('--resume',action='store_true')
    args = cli.parse_args()
    run(args.folder,args.resume)
