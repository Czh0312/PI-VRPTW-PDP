"""Locked-method extension to every other strict 50-order development repetition."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
import os

from tools.data.build_jakarta_v2 import rows
from .strict_experiment import DATA
from .compare_reuse import (plan, source, read, sha, require, caps, instance, solve)


def extension(folder):
    parent = plan()
    require(parent==read(folder/'plan.json'),'R01 contract changed')
    templates = [j for j in parent['tasks'] if j['orders']==50]
    cases = [r for r in rows(DATA/'case_index.csv') if r['scenario']=='tight' and
             r['split']=='development' and int(r['orders'])==50 and 2<=int(r['case'][-2:])<=7]
    require(len(cases)==30 and len({r['case'] for r in cases})==30,'Development repetitions')
    jobs = []
    for row in cases:
        case = row['case']
        require(case.startswith(row['hub']+'_050_R') and int(row['boxes'])==50,case)
        for job in templates:
            if job['case'].split('_')[0]!=row['hub']:
                continue
            jobs.append(dict(job,case=case,file=row['file'],sha256=row['sha256'],
                        radius=float(row['min_original_offsite_km']),key=job['key'].replace(job['case'],case)))
    require(len(jobs)==len({j['key'] for j in jobs})==240 and
            all(j['seed']==42 and j['seconds']==6 and j['scenario']=='tight' for j in jobs),'Panel')
    return dict(parent=sha(folder/'plan.json'),source=source('development_reuse'),tasks=jobs,
                workers=parent['workers'],threads=1,iterations=parent['iterations'],seed=42,seconds=6,
                arms=['v2','v3'])


def freight(root,job):
    first = caps.transport(instance(job),job,root)
    return first['result']['info']['status']


def task(root,arm,job,code,ok):
    if ok or job['policy']=='joint':
        return solve(root/arm,arm,job,code)
    # A missing freight solution is a recorded failure of the locked policy.
    path = caps.first_path(root,job)
    dest = root/arm/'routes'/(job['key']+'.json')
    require(sha(path)==code and not dest.exists(),path)
    caps.save(dest,dict(job=job,arm=arm,first_sha256=code,result=None,
                        reason='no_transport_assignment',wall=read(path)['wall']))
    return 'NO_SOLUTION_FOUND'


def run(folder,resume):
    spec = extension(folder)
    root = folder/'development'
    if resume:
        require(read(root/'plan.json')==spec,'Changed methods or inputs')
    else:
        root.mkdir(exist_ok=False)
        caps.save(root/'plan.json',spec)
    for sub in ('transport','v2/transport','v3/transport','v2/routes','v3/routes'):
        (root/sub).mkdir(parents=True,exist_ok=resume)
    for k in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
        os.environ[k]='1'
    with ProcessPoolExecutor(max_workers=spec['workers']) as pool:
        first = [j for j in spec['tasks'] if j['policy']=='sequential' and j['labels']==[100]]
        require(len(first)==30,'One freight decision per development case')
        jobs = [pool.submit(freight,root,j) for j in first]
        print('Freight',dict(Counter(f.result() for f in as_completed(jobs))),flush=True)
        stages = {}
        for j in first:
            path = caps.first_path(root,j)
            stages[j['case']] = sha(path),read(path)['result']['feasible']
            for arm in spec['arms']:
                dest = caps.first_path(root/arm,j)
                if not dest.exists():
                    with dest.open('xb') as f:
                        f.write(path.read_bytes())
                require(sha(dest)==sha(path),dest)
        manifest = root/'freight.json'
        hashes = {c:h for c,(h,_) in stages.items()}
        if manifest.exists():
            require(read(manifest)==hashes,manifest)
        else:
            caps.save(manifest,hashes)
        futures = []
        for i,j in enumerate(spec['tasks']):
            arms = spec['arms'] if (i//2)%2 else spec['arms'][::-1]
            for arm in arms:
                path = root/arm/'routes'/(j['key']+'.json')
                if path.exists():
                    prior = read(path)
                    require(resume and prior['job']==j and prior['arm']==arm,path)
                    continue
                futures.append(pool.submit(task,root,arm,j,*stages[j['case']]))
        count = Counter()
        for n,f in enumerate(as_completed(futures),1):
            count[f.result()] += 1
            if n%60==0 or n==len(futures):
                print(n,len(futures),dict(count),flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.folder,args.resume)
