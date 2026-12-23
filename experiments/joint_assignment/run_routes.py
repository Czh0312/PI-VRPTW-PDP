"""V7: two independent runs of the whole development panel with a frozen comparator."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from tools.data.build_jakarta_v2 import rows
from . import route_search, run_full_load
from .gap_panel import caps, problem, read, require, route, sha, source, threads

BASE = run_full_load.REFERENCE
FULL = BASE.parent/'m6_joint_full_20261217'
LOCKS = {BASE:'78781343b61c596299fde76dc244252c70c0b52d2304900d33cd617f8129aedf',
         FULL:'bcb348b6f99c56b9b552b5fd99e66b9e5ef212612e7bf97be1b0b7f865d53e1f'}
ARMS = ('forward','reverse')


def plan():
    for path,code in LOCKS.items():
        require(sha(path/'evidence/files.json')==code,path)
        files = read(path/'evidence/files.json')
        inputs = ('plan.json','audit/combined.csv','audit/residual.csv') if path==FULL else ('plan.json','v6/plan.json')
        for f in inputs:
            require(sha(path/f)==files[f],f)
    require(read(FULL/'plan.json')==run_full_load.plan(),'Changed V6 or full-load code')
    config = read(BASE/'v6/plan.json')
    jobs = config['tasks']
    records = rows(FULL/'audit/combined.csv')
    focus = [r for r in records if r['focus']=='1' and r['both_loss']=='1']
    keys = {r['key'] for r in focus}
    half = {r['key'] for r in focus if r['pct']=='50'}
    same = {r['key'] for r in focus if r['reverse_changed_orders']==r['forward_changed_orders']=='0'}
    require(keys=={r['key'] for r in rows(FULL/'audit/residual.csv') if r['focus']=='1'}
            and (len(keys),len(half),len(same),len(half&same))==(37,12,12,4),'Cohort drift')
    require(len(jobs)==280 and {j['key'] for j in jobs}=={r['key'] for r in records} and
            all(j['policy']=='joint' and j['scenario'] in ('strict','mixed') and j['orders']==50 and
                j['case'][-2:] in ('01','02','03','04','05','06','07') for j in jobs),'Development cases')
    return dict(source={n:source(n) for n in ('run_routes','route_search')},tasks=jobs,
                references={p.name:code for p,code in LOCKS.items()},focus=sorted(keys),half=sorted(half),
                same=sorted(same),arms=list(ARMS),workers=config['workers'],seed=config['seed'],
                seconds=config['seconds'],iterations=config['iterations'],margin=route_search.MARGIN,
                order='focus in both directions, then remainder in both directions')


def solve(root,arm,j):
    q = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    record = route_search.schedule(q)
    path = route(root,arm,j)
    require(not path.exists(),path)
    caps.save(path,dict(job=j,arm=arm,**record))
    return record['result']['feasible'],record['wall']>j['seconds']


def run(root,resume):
    cfg = plan()
    if resume:
        require(read(root/'plan.json')==cfg,'Changed experiment')
    else:
        root.mkdir(parents=True,exist_ok=False)
        caps.save(root/'plan.json',cfg)
    threads()
    for arm in ARMS:
        (root/arm/'routes').mkdir(parents=True,exist_ok=resume)
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        for focus in (True,False):
            subset = [j for j in cfg['tasks'] if (j['key'] in cfg['focus'])==focus]
            for arm in ARMS:
                jobs = subset if arm=='forward' else subset[::-1]
                pending = []
                for j in jobs:
                    path = route(root,arm,j)
                    if path.exists():
                        require(resume and read(path)['job']==j and read(path)['arm']==arm,path)
                        continue
                    pending.append(pool.submit(solve,root,arm,j))
                feasible = late = 0
                for i,f in enumerate(as_completed(pending),1):
                    ok,over = f.result()
                    feasible += ok
                    late += over
                    if i%35==0 or i==len(pending):
                        print(arm,len(subset),i,'valid',feasible,'late',late,flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.root,args.resume)
