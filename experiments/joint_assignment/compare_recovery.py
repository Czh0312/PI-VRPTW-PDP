"""Independent replication of the V4b fallback on the entire V4 development panel."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
import os

from . import recovery_seed
from .compare_stability import V3, caps, instance, read, require, sha, source, spec as baseline
from .compare_reuse import check_first

ARMS = ('v4b_1','v4b_2')


def spec():
    original = baseline()
    modules = {n:source(n) for n in ('recovery_seed','compare_recovery')}
    return dict(original,arms=list(ARMS),methods=['v4b'],recovery_source=modules,
                recovery_maps=recovery_seed.MAX_MAPS,per_map=recovery_seed.PER_MAP)


def solve(root,arm,j,code):
    p = instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    first = check_first(caps.first_path(root,j),j,code) if j['policy']=='sequential' else None
    rec = recovery_seed.schedule(p,j['policy'],first)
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
        for repeat,arm in enumerate(ARMS,1):
            futures = []
            jobs = manifest['tasks']
            for job in (jobs if repeat==1 else jobs[::-1]):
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
