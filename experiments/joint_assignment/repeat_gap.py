"""Repeat all 280 V6 jobs in forward order. No selection between repeats."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import gap_search
from .gap_panel import caps, collect, problem, read, require, route, sha, source, threads
from .run_gap import experiment


def schedule(root,job):
    p = problem(job).with_options(pool_max=job['cap'],free_assignment=True)
    record = gap_search.schedule(p)
    dest = route(root,'repeat',job)
    require(not dest.exists(),dest)
    caps.save(dest,dict(job=job,**record))
    return 'repeat',record['result']['info']['status'],record['wall']>job['seconds']


def plan(root):
    config = experiment(root)
    require(read(root/'v6/plan.json')==config,'Changed challenger')
    return dict(reference=sha(root/'v6/plan.json'),launcher=source('repeat_gap'),order='forward')


def run(root,resume):
    manifest = plan(root)
    config = read(root/'v6/plan.json')
    path = root/'repeat/plan.json'
    if resume:
        require(read(path)==manifest, 'Repeat drift')
    else:
        path.parent.mkdir(exist_ok=False)
        caps.save(path,manifest)
    (path.parent/'routes').mkdir(exist_ok=resume)
    threads()
    with ProcessPoolExecutor(max_workers=config['workers']) as pool:
        pending = []
        for job in config['tasks']:
            dest = route(root,'repeat',job)
            if dest.exists():
                require(resume and read(dest)['job']==job, dest)
                continue
            pending.append(pool.submit(schedule,root,job))
        collect(pending)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.folder,args.resume)
