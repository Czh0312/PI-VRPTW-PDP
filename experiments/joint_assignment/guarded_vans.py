"""Repeat the complete V8 panel with a load check before admitting each batch."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import os
from pathlib import Path
from time import perf_counter, sleep

from . import audit_vans, run_vans
from .gap_panel import caps, read, require, route, source, threads
from .run_vans import ARMS, BASE, joint_key

# One-minute system load, on the eight-core development machine.
LOAD_LIMIT = 10.
MAX_WAIT = 60.


def batches(cfg):
    used = set()
    for group in (cfg['targets'],cfg['focus'],[joint_key(j) for j in cfg['tasks']]):
        keys = set(group)-used
        used.update(keys)
        jobs = [j for j in cfg['tasks'] if joint_key(j) in keys]
        for arm in ARMS:
            seq = jobs if arm=='forward' else jobs[::-1]
            for i in range(0,len(seq),cfg['batch']):
                yield f'{len(keys)}_{arm}_{i:03}.json',arm,seq[i:i+cfg['batch']]


def header():
    return dict(source=source('guarded_vans'),load_limit=LOAD_LIMIT,max_wait=MAX_WAIT)


def run(root):
    cfg = run_vans.plan()
    threads()
    root.mkdir(parents=True,exist_ok=False)
    caps.save(root/'plan.json',cfg)
    caps.save(root/'admission.json',header())
    codes = read(BASE/'evidence/files.json')
    (root/'batches').mkdir()
    for arm in ARMS:
        (root/arm/'routes').mkdir(parents=True)
    peak = cuts = total = 0
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        for name,arm,jobs in batches(cfg):
            start = perf_counter()
            before = os.getloadavg()[0]
            while os.getloadavg()[0]>LOAD_LIMIT and perf_counter()-start<MAX_WAIT:
                sleep(min(2.,max(0.,MAX_WAIT-(perf_counter()-start))))
            load = os.getloadavg()[0]
            tick = perf_counter()
            pending = []
            for j in jobs:
                payment = j['policy']=='sequential'
                code = codes[caps.first_path(Path(),j).as_posix()] if payment else None
                pending.append(pool.submit(run_vans.solve,root,arm,j,code))
            for f in pending:
                t,cut = f.result()
                total += 1
                peak,cuts = max(peak,t),cuts+cut
            end = perf_counter()
            sleep(cfg['pause'])
            caps.save(root/'batches'/name,dict(keys=[j['key'] for j in jobs],resumed=[],
                      elapsed=end-tick,idle=perf_counter()-end,wait=tick-start,
                      load_before=before,load_launch=load))
            print(total,arm,'peak',round(peak,4),'cuts',cuts,
                  'load',round(load,1),'wait',round(tick-start,1),flush=True)


def verify(root,check):
    cfg = run_vans.plan()
    require(read(root/'admission.json')==header(),'Changed admission protocol')
    for name,arm,jobs in batches(cfg):
        log = read(root/'batches'/name)
        require(not log['resumed'] and log['keys']==[j['key'] for j in jobs]
                and (log['load_launch']<=LOAD_LIMIT or log['wait']>=MAX_WAIT)
                and log['idle']>=cfg['pause'] and all(route(root,arm,j).exists() for j in jobs),name)
    audit_vans.report(root,check)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    if not args.check:
        run(args.root)
    verify(args.root,args.check)
