"""A fresh matched comparison of V3 and V3b over all strict 50-order development cases."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import os
from pathlib import Path

from . import balanced_reuse
from .compare_reuse import (BASE, SEED, SECONDS, source, caps, check_first, instance, plan, read,
                            require, sha, solver)
from .development_reuse import extension

V3 = BASE.parent/'m6_strict_v3_20261216'
ARMS = ('v3','balanced')


def spec():
    require(sha(V3/'evidence/files.json')=='efa3f44008a25d47e452d79cf328a3a19909b06cbfc5e4bf3e4ba001f7c55d4a'
            and sha(V3/'evidence/modules.json')=='5a147646228d6cc409ce95b17266502dc30cd1431e3778ef8ba3d1de25bc236b',
            'V3 evidence changed')
    evidence = read(V3/'evidence/files.json')
    for name,code in read(V3/'evidence/modules.json').items():
        require(source(name)==code,name)
    original = plan()
    extra = extension(V3)
    require(original==read(V3/'plan.json') and extra==read(V3/'development/plan.json'),'Source jobs')
    tasks = [j for j in original['tasks'] if j['orders']==50]+extra['tasks']
    first = {}
    for j in tasks:
        path = caps.first_path(V3/('v3' if j['case'].endswith('_R01') else 'development'),j)
        rel = path.relative_to(V3).as_posix()
        require(evidence[rel]==sha(path),path)
        first[j['case']] = dict(path=rel,sha=evidence[rel])
    require(len(tasks)==len({j['key'] for j in tasks})==280 and len(first)==35,'Full panel')
    return dict(seed=SEED,seconds=SECONDS,iterations=original['iterations'],workers=8,threads=1,
                first=first,arms=list(ARMS),tasks=tasks,
                source={n:source(n) for n in ('balanced_reuse','compare_balanced')})


def solve(root,arm,j,code):
    p = instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    first = check_first(caps.first_path(root,j),j,code) if j['policy']=='sequential' else None
    rec = (solver.schedule(p,j['policy'],first,'v3') if arm=='v3'
           else balanced_reuse.schedule(p,j['policy'],first))
    if first:
        rec['first_sha256'] = code
    path = root/'routes'/(j['key']+'.json')
    require(not path.exists() and rec['result']['info']['seed']==SEED==42,path)
    caps.save(path,dict(arm=arm,job=j,**rec))
    return rec['result']['info']['status']


def run(folder,resume):
    settings = spec()
    if resume:
        require(read(folder/'plan.json')==settings,'Unexpected plan')
    else:
        folder.mkdir(exist_ok=False,parents=True)
        caps.save(folder/'plan.json',settings)
    for arm in ARMS:
        for sub in ('transport','routes'):
            (folder/arm/sub).mkdir(exist_ok=resume,parents=True)
        for f in settings['first'].values():
            path = folder/arm/'transport'/Path(f['path']).name
            if not path.exists():
                with path.open('xb') as stream:
                    stream.write((V3/f['path']).read_bytes())
            require(sha(path)==f['sha'],path)
    for var in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
        os.environ[var]='1'
    with ProcessPoolExecutor(max_workers=settings['workers']) as pool:
        futures = []
        for i,job in enumerate(settings['tasks']):
            for arm in ARMS if (i//2)%2 else ARMS[::-1]:
                path = folder/arm/'routes'/(job['key']+'.json')
                if path.exists():
                    require(resume and read(path)['job']==job and read(path)['arm']==arm,path)
                    continue
                futures.append(pool.submit(solve,folder/arm,arm,job,settings['first'][job['case']]['sha']))
        counts = Counter()
        print('Tasks',len(futures),flush=True)
        for n,f in enumerate(as_completed(futures),1):
            counts[f.result()] += 1
            if n%80==0 or n==len(futures):
                print(n,dict(counts),flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.folder,args.resume)
