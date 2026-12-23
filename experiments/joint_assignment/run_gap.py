"""Run the joint challenger independently. Its timed prefix is an unmodified V5 search."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import gap_search
from .gap_panel import caps, collect, plan, problem, read, require, route, sha, source, threads


def experiment(root):
    cfg = plan()
    require(cfg==read(root/'plan.json'),'Control release changed')
    jobs = [j for j in cfg['tasks'] if j['policy']=='joint']
    return dict(panel=sha(root/'plan.json'),tasks=jobs,workers=cfg['workers'],
                modules={n:source(n) for n in ('run_gap','gap_search')},
                seconds=cfg['seconds'],iterations=cfg['iterations'],seed=cfg['seed'],
                sites=gap_search.SITES,layouts=gap_search.LAYOUTS,combinations=gap_search.COMBINATIONS,
                daily_maps=gap_search.DAILY_MAPS,polish=gap_search.POLISH,margin=gap_search.MARGIN)


def solve(root,j):
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    rec = gap_search.schedule(p)
    dest = route(root,'v6',j)
    require(not dest.exists(),dest)
    caps.save(dest,dict(job=j,**rec))
    return 'v6',rec['result']['info']['status'],rec['wall']>j['seconds']


def run(root,resume):
    cfg = experiment(root)
    path = root/'v6/plan.json'
    if resume:
        require(read(path)==cfg,'Changed plan')
    else:
        path.parent.mkdir(exist_ok=False)
        caps.save(path,cfg)
    (path.parent/'routes').mkdir(exist_ok=resume)
    threads()
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        pending = []
        for j in reversed(cfg['tasks']):
            dest = route(root,'v6',j)
            if dest.exists():
                require(resume and read(dest)['job']==j,dest)
                continue
            pending.append(pool.submit(solve,root,j))
        collect(pending)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.root,args.resume)
