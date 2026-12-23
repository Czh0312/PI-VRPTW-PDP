"""V4b vs V5: interleaved, unselected repetitions of the complete tight development panel."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import os
from pathlib import Path
import platform

from tools.data.build_jakarta_v2 import digest, json_bytes
from . import recovery_seed, stable_search, strict_experiment, wave_candidates
from .compare_dispatch import BASE, reference
from .compare_recovery import V3, caps, check_first, instance, read, require, sha, source

ARCHIVE = V3.parent/'m6_strict_v4b_20261216'
LOCKS = {
    'evidence/files.json': '186f9bb7b59192ca99b177050ab785dc3330fb6a4a82213ad9fc95a547377fcd',
    'plan.json': '6a4595155c35469d35434618bd84f74314e82721b700b1b3b1c355700111e5d2',
    'evidence/modules.json': 'e6909cf1dbf9ee8dba51b7c59e1dbab04c474be82392270708b9e2583e96d31b',
}
METHODS = ('v4b','v5')
ARMS = tuple(f'{method}_{r}' for r in (1,2) for method in METHODS)
# The compatible M6 release pins phase8_scenarios.load to mandatory pickup.
# Never resume a historical run under a different solver fingerprint.
FULL_COMPATIBLE = '3ec0437c63c50f3584904fb3d88001f006862dd0c98966c2f78922e62e450dcd'


def original():
    for path,code in LOCKS.items():
        require(sha(ARCHIVE/path)==code,path)
    for name,code in read(ARCHIVE/'evidence/modules.json').items():
        require(source(name)==code,name)
    return read(ARCHIVE/'plan.json')


def spec():
    plan = original()
    # Revalidate the original strict input release and solver fingerprint. Record
    # this machine separately from the Windows environment of the sealed archive.
    reference()
    before = read(BASE/'plan.json')
    local = strict_experiment.plan(BASE,before['workers'])
    fingerprint = digest(json_bytes(dict(sorted(local['source'].items()))))
    require({k for k in local.keys() | before.keys() if local.get(k)!=before.get(k)}
            <= {'python','platform','source'} and
            (local['source']==before['source'] or fingerprint==FULL_COMPATIBLE),
            'Strict input or solver drift')
    require((plan['seconds'],plan['seed'],plan['iterations'],plan['repetitions'])==(6,42,100000,2),
            'Resource contract')
    jobs = plan['tasks']
    cases = {f'CS{h}_050_R0{r}' for h in range(1,6) for r in range(1,8)}
    expected = {(c,k,pol) for c in cases for k in (50,40,30,25) for pol in ('joint','sequential')}
    require(len(jobs)==280 and {(j['case'],j['cap'],j['policy']) for j in jobs}==expected and
            len({j['key'] for j in jobs})==280 and set(plan['first'])==cases and
            all(j['scenario']=='tight' and j['seed']==42 and j['orders']==j['boxes']==50
                and j['seconds']==6 and j['labels']==[2*j['cap']] for j in jobs),'Panel drift')
    for f in plan['first'].values():
        require(sha(V3/f['path'])==f['sha'],f['path'])
    modules = ('stable_seed','recovery_seed','dispatch_v2','dispatch_v3','return_waves',
               'wash_schedule','stable_search','wave_candidates','compare_search','compare_dispatch')
    return dict(plan,methods=list(METHODS),arms=list(ARMS),archive=LOCKS,model_source_sha256=fingerprint,
                source={n:source(n) for n in modules},platform=platform.system(),
                python=platform.python_version(),machine=platform.machine(),
                alns_steps=stable_search.ALNS_STEPS,finalists=stable_search.FINALISTS,
                combinations=wave_candidates.COMBINATIONS,exchanges=stable_search.EXCHANGES,
                criteria=['both_feasible','same_start','same_final','mae','p95','maximum',
                          'cost_by_policy','paired_wins_ties_losses','persistent_losses','timing'])


def solve(folder, arm, job, code):
    root = folder/arm
    p = instance(job).with_options(pool_max=job['cap'],free_assignment=True)
    first = check_first(caps.first_path(root,job),job,code) if job['policy']=='sequential' else None
    solver = {'v4b':recovery_seed,'v5':stable_search}[arm.split('_')[0]]
    rec = solver.schedule(p,job['policy'],first)
    if first:
        rec['first_sha256'] = code
    path = root/'routes'/(job['key']+'.json')
    require(not path.exists(),path)
    caps.save(path,dict(arm=arm,job=job,**rec))
    return rec['result']['info']['status']


def order(jobs, rep):
    for i,j in enumerate(jobs):
        methods = METHODS if (i//2+rep)%2 else METHODS[::-1]
        for method in methods:
            yield f'{method}_{rep}', j


def run(folder,resume):
    plan = spec()
    if resume:
        require(read(folder/'plan.json')==plan,'Configuration or source changed')
    else:
        folder.mkdir(exist_ok=False,parents=True)
        caps.save(folder/'plan.json',plan)
    for arm in ARMS:
        for key in ('routes','transport'):
            (folder/arm/key).mkdir(parents=True,exist_ok=resume)
        for f in plan['first'].values():
            path = folder/arm/'transport'/Path(f['path']).name
            if not path.exists():
                with path.open('xb') as stream:
                    stream.write((V3/f['path']).read_bytes())
            require(sha(path)==f['sha'],path)
    for key in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','VECLIB_MAXIMUM_THREADS','MKL_NUM_THREADS'):
        os.environ[key] = '1'
    with ProcessPoolExecutor(max_workers=plan['workers']) as pool:
        for rep in (1,2):
            futures = []
            for arm,j in order(plan['tasks'],rep):
                path = folder/arm/'routes'/(j['key']+'.json')
                if path.exists():
                    rec = read(path)
                    require(resume and rec['job']==j and rec['arm']==arm and 'result' in rec,path)
                    continue
                futures.append(pool.submit(solve,folder,arm,j,plan['first'][j['case']]['sha']))
            print('Repeat',rep,'pending',len(futures),flush=True)
            counts = Counter()
            try:
                for n,f in enumerate(as_completed(futures),1):
                    counts[f.result()] += 1
                    if n%80==0 or n==len(futures):
                        print(rep,n,dict(counts),flush=True)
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
