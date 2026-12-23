"""Sensitivity check: allow the paid, locked policy the identical V7 scheduling moves.

Run the unmodified routine to capture its first two checkpoints. Discard all
later passes before storing anything: those may change a customer's warehouse.
No probe output is available to the main solver.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from time import perf_counter

from . import acceptance_search, route_search
from .gap_panel import caps, check_first, problem, read, require, sha, source, threads
from .run_routes import ARMS, BASE, plan as release


def plan(root):
    panel = release()
    require(panel==read(root/'plan.json'),'V7 release changed')
    jobs = {j['key']:j for j in read(BASE/'plan.json')['tasks']}
    return dict(panel=sha(root/'plan.json'),source=source('probe_routes'),workers=panel['workers'],
                tasks=[jobs[k.removesuffix('joint')+'sequential'] for k in panel['focus']],
                arms=list(ARMS),stages=['truck','fixed'])


def solve(root,arm,j,code):
    q = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    first = check_first(caps.first_path(BASE,j),j,code)
    start = perf_counter()-first['wall']
    rec = acceptance_search.schedule(q,'sequential',first)
    rec['result']['info']['partial_collection'] = True
    prefix = dict(rec,first_sha256=code,job=j,repeat=1)
    base = rec['result']
    require(base['feasible'] and base['assignment']==first['result']['assignment'],j['key'])
    # Charge freight iterations without altering the archived V5 accounting.
    used = first['result']['info']['iterations']+base['info']['iterations']
    charged = dict(base,info=dict(base['info'],iterations=used))
    _,_,_,stages,_ = route_search.improve(q,charged,start,start+j['seconds']-route_search.MARGIN)
    locked = stages[:2]
    require([s['stage'] for s in locked]==['truck','fixed'] and
            all(s['assignment']==base['assignment'] for s in locked),j['key'])
    path = root/'locked'/arm/(j['key']+'.json')
    require(not path.exists(),path)
    caps.save(path,dict(prefix=prefix,stages=locked,wall=locked[-1]['elapsed'],
                        iterations=used+locked[-1]['evaluated'],arm=arm,job=j))
    return locked[-1]['elapsed']


def run(root,resume):
    cfg = plan(root)
    folder = root/'locked'
    if resume:
        require(read(folder/'plan.json')==cfg,folder)
    else:
        folder.mkdir(exist_ok=False)
        caps.save(folder/'plan.json',cfg)
    codes = read(BASE/'evidence/files.json')
    threads()
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        for arm in ARMS:
            (folder/arm).mkdir(exist_ok=resume)
            jobs = cfg['tasks'] if arm=='forward' else cfg['tasks'][::-1]
            waiting = [pool.submit(solve,root,arm,j,codes[caps.first_path(Path(),j).as_posix()])
                       for j in jobs if not (resume and (folder/arm/(j['key']+'.json')).exists())]
            times = [f.result() for f in as_completed(waiting)]
            print(arm,len(times),'locked schedules, latest checkpoint',max(times,default=0),flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.root,args.resume)
