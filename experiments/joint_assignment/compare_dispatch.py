"""Strict V2. One paid freight decision per instance and a matched V1 timing control."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import os
from pathlib import Path

from tools.data.build_jakarta_v2 import digest
from . import dispatch_v2, phase5, strict_experiment as baseline
from .strict_experiment import PROJECT_ROOT, SECONDS, SEED, caps, instance, read, require, sha

BASE = PROJECT_ROOT/'output/experiments/m6_strict_v1_20261216'
MANIFEST = 'd9472941d40ca99dc2927322742be3ed268897dca0882335de25488374b38f11'
FILES = 'afedd539cf9d2673b13379cc222b19d2ad20f2fc14fef6e8827885ed4fe8ed89'
LEVELS = ('tight','ratio2','strict')
BLOCKS = tuple((s,n) for s in LEVELS for n in (50,20,7))


def reference():
    require(sha(BASE/'plan.json')==MANIFEST and sha(BASE/'evidence/files.json')==FILES,'Unrecognized V1')
    return read(BASE/'evidence/files.json')


def scope(j):
    return j['policy'] in ('joint','sequential') and j['scenario'] in LEVELS


def plan():
    hashes = reference()
    previous = read(BASE/'plan.json')
    require(previous==baseline.plan(BASE,previous['workers']),'Changed inputs, resources or reference solver')
    jobs = [j for j in previous['tasks'] if scope(j)]
    first = {}
    for j in jobs:
        require(j['seed']==SEED==42 and j['seconds']==SECONDS==6 and j['model']==6
                and 1<=int(j['case'][-2:])<=7, j['key'])
        path = caps.first_path(BASE,j)
        rel = path.relative_to(BASE).as_posix()
        if rel not in first:
            require(sha(path)==hashes[rel],path)
            first[rel] = hashes[rel]
    require(len(first)==135 and len(jobs)==1020 and len({j['key'] for j in jobs})==1020
            and Counter(j['scenario'] for j in jobs)==dict(tight=120,strict=840,ratio2=60),'Panel')
    sources = {f.name:digest(f.read_text(encoding='utf8').encode())
               for f in (Path(__file__),Path(dispatch_v2.__file__))}
    return dict(reference=MANIFEST,evidence=FILES,source=sources,seed=SEED,seconds=SECONDS,
                iterations=phase5.ITERATIONS,workers=8,threads=1,first=first,tasks=jobs,
                repeat=[j['key'] for j in jobs if j['scenario']=='tight'])


def check_first(path, job, code):
    require(sha(path)==code, path)
    f = read(path)
    info = f['result']['info']
    require(f['sha256']==job['sha256'] and f['seed']==info['seed']==SEED and f['result']['feasible']
            and 0<f['wall']<SECONDS and info['iterations']<=phase5.ITERATIONS//2
            and info['objective_mode']=='transport' and info['free_assignment'],path)
    return f


def solve_one(root,version,j,code):
    base = root/version
    p = instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    first = check_first(caps.first_path(base,j),j,code) if j['policy']=='sequential' else None
    if version=='v2':
        record = dispatch_v2.schedule(p,j['policy'],first)
    else:
        require(version=='repeat' and j['scenario']=='tight',version)
        record = phase5.schedule(p,j['policy'],SEED,SECONDS,first)
    if first:
        record['first_sha256'] = code
    info = record['result']['info']
    require(info['seed']==SEED and info['objective_mode']=='total_cost' and info['pool_max']==j['cap']
            and info['free_assignment']==(j['policy']=='joint'),j['key'])
    path = base/'routes'/(j['key']+'.json')
    require(not path.exists(),path)
    caps.save(path,dict(job=j,**record))
    return info['status']


def prepare(folder, spec, resume):
    if resume:
        require(read(folder/'plan.json')==spec,'Plan or source changed')
    else:
        folder.mkdir(parents=True,exist_ok=False)
        caps.save(folder/'plan.json',spec)
    for version in ('v2','repeat'):
        for sub in ('transport','routes'):
            (folder/version/sub).mkdir(parents=True,exist_ok=resume)
        for name,code in spec['first'].items():
            if version=='repeat' and not name.startswith('transport/tight_'):
                continue
            dest = folder/version/name
            if not dest.exists():
                with dest.open('xb') as f:
                    f.write((BASE/name).read_bytes())
            require(sha(dest)==code,dest)


def run(folder,resume):
    spec = plan()
    prepare(folder,spec,resume)
    print(len(spec['tasks']),'candidate and',len(spec['repeat']),'control tasks',flush=True)
    for k in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
        os.environ[k]='1'
    with ProcessPoolExecutor(max_workers=spec['workers']) as executor:
        for level,n in BLOCKS:
            todo = []
            for j in spec['tasks']:
                if (j['scenario'],j['orders'])!=(level,n):
                    continue
                versions = ('v2','repeat') if level=='tight' else ('v2',)
                for v in versions:
                    path = folder/v/'routes'/(j['key']+'.json')
                    if path.exists():
                        require(resume and read(path)['job']==j,path)
                        continue
                    rel = caps.first_path(BASE,j).relative_to(BASE).as_posix()
                    todo.append((v,j,spec['first'][rel]))
            fs = [executor.submit(solve_one,folder,*args) for args in todo]
            counts = Counter()
            for i,f in enumerate(as_completed(fs),1):
                counts[f.result()] += 1
                if i%70==0 or i==len(fs):
                    print(level,n,i,'/',len(fs),dict(counts),flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.folder,args.resume)
