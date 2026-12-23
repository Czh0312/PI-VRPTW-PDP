"""Both orders of the 70-case full-stock panel. No reference solution is loaded by solve()."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import full_load, run_gap
from .gap_panel import ARCHIVE, caps, collect, problem, read, require, route, sha, source, threads

REFERENCE = ARCHIVE.parent/'m6_joint_gap_20261217'
ARMS = ('forward','reverse')


def plan():
    cfg = run_gap.experiment(REFERENCE)
    require(read(REFERENCE/'v6/plan.json')==cfg,'Changed V6 experiment')
    jobs = [j for j in cfg['tasks'] if j['cap']==j['boxes']]
    require(len(jobs)==70 and all(j['labels']==[100] for j in jobs),'Missing full-stock jobs')
    return dict(tasks=jobs,workers=cfg['workers'],source={k:source(k) for k in ('run_full_load','full_load')},
                original=sha(REFERENCE/'evidence/files.json'),v6=sha(REFERENCE/'v6/plan.json'),
                arms=list(ARMS),seconds=cfg['seconds'],seed=cfg['seed'],iterations=cfg['iterations'])


def solve(root,arm,j):
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    record = full_load.schedule(p)
    path = route(root,arm,j)
    require(not path.exists(),path)
    caps.save(path,dict(job=j,arm=arm,**record))
    return arm,record['result']['info']['status'],record['wall']>j['seconds']


def run(root,resume):
    cfg = plan()
    if resume:
        require(read(root/'plan.json')==cfg,root)
    else:
        root.mkdir(parents=True,exist_ok=False)
        caps.save(root/'plan.json',cfg)
    threads()
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        for arm in ARMS:
            jobs = cfg['tasks'] if arm=='forward' else cfg['tasks'][::-1]
            route(root,arm,jobs[0]).parent.mkdir(parents=True,exist_ok=resume)
            collect([pool.submit(solve,root,arm,j) for j in jobs if not (resume and route(root,arm,j).exists())])


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.root,args.resume)
