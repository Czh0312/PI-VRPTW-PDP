"""Reproduce each tight 50-order task twice with seed 42; no best-of-two selection."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
import os

from . import stable_seed
from .compare_balanced import V3, spec as baseline, caps, instance, read, require, sha, source
from .compare_reuse import check_first

PREV = V3.parent/'m6_strict_v3b_full_20261216'
ARMS = ('v3b_1','v4_1','v3b_2','v4_2')


def spec():
    require(sha(PREV/'evidence/files.json')=='5f5da96165a4db40024294c09409dd161f11ead760cf8333498965af70023abe'
            and sha(PREV/'evidence/modules.json')=='4d24ecfb34f0fac9bbf25979abcf5bad2ed154e1e1b37c6cb21291c5c878cf52',
            'Reference changed')
    for name,code in read(PREV/'evidence/modules.json').items():
        require(source(name)==code,name)
    plan = baseline()
    require(plan==read(PREV/'plan.json') and plan['seed']==42 and plan['seconds']==6 and
            plan['iterations']==100000 and plan['workers']==8,'Budget changed')
    tasks = plan['tasks']
    require(len(tasks)==280 and all(j['scenario']=='tight' and j['orders']==50 and
            j['policy'] in ('sequential','joint') and 1<=int(j['case'][-2:])<=7 and
            j['seed']==42 and j['seconds']==6 and j['case'] in plan['first'] for j in tasks),
            'Development tasks only')
    return dict(plan,arms=list(ARMS),parent=sha(PREV/'plan.json'),repetitions=2,
                methods=['v3b','v4'],source={n:source(n) for n in ('stable_seed','compare_stability')})


def solve(root,arm,j,code):
    p = instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    first = check_first(caps.first_path(root,j),j,code) if j['policy']=='sequential' else None
    rec = stable_seed.schedule(p,j['policy'],first,arm.split('_')[0])
    if first:
        rec['first_sha256'] = code
    path = root/'routes'/(j['key']+'.json')
    info = rec['result']['info']
    require(not path.exists() and info['seed']==42 and info['free_assignment']==(j['policy']=='joint')
            and info['objective_mode']=='total_cost',path)
    caps.save(path,dict(arm=arm,job=j,**rec))
    return info['status']


def run(folder,resume):
    manifest = spec()
    if not resume:
        folder.mkdir(parents=True,exist_ok=False)
        caps.save(folder/'plan.json',manifest)
    else:
        require(read(folder/'plan.json')==manifest,'Plan or source changed')
    for arm in ARMS:
        for sub in ('transport','routes'):
            (folder/arm/sub).mkdir(exist_ok=resume,parents=True)
        for f in manifest['first'].values():
            path = folder/arm/'transport'/Path(f['path']).name
            if not path.exists():
                with path.open('xb') as stream:
                    stream.write((V3/f['path']).read_bytes())
            require(sha(path)==f['sha'],path)
    for name in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
        os.environ[name]='1'
    with ProcessPoolExecutor(max_workers=manifest['workers']) as workers:
        for repeat in (1,2):
            futures = []
            for i,job in enumerate(manifest['tasks']):
                methods = manifest['methods']
                if (i//2+repeat)%2:
                    methods = methods[::-1]
                for method in methods:
                    arm = f'{method}_{repeat}'
                    path = folder/arm/'routes'/(job['key']+'.json')
                    if path.exists():
                        rec = read(path)
                        require(resume and rec['job']==job and rec['arm']==arm,path)
                        continue
                    code = manifest['first'][job['case']]['sha']
                    futures.append(workers.submit(solve,folder/arm,arm,job,code))
            counts = Counter()
            print('Repetition',repeat,'tasks',len(futures),flush=True)
            try:
                for n,f in enumerate(as_completed(futures),1):
                    counts[f.result()] += 1
                    if n%80==0 or n==len(futures):
                        print(repeat,n,dict(counts),flush=True)
            except Exception:
                for f in futures:
                    f.cancel()
                raise


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('folder',type=Path)
    cli.add_argument('--resume',action='store_true')
    args = cli.parse_args()
    run(args.folder,args.resume)
