"""Run both V9 policies twice, charging the independent freight decision in full at every cap."""
import argparse
from pathlib import Path
from time import process_time

from . import fair_panel, locked_repair, repair_search
from .fair_panel import ARMS, key
from .gap_panel import caps, check_first, problem, read, require, route, sha, source


def settings(root):
    cfg = fair_panel.plan()
    require(cfg==read(root/'plan.json'),'Changed stage-one panel')
    codes = read(root/'paid.json')
    for arm in ARMS:
        require(set(codes[arm])=={key(j) for j in cfg['first']},arm)
        for j in cfg['first']:
            path = caps.first_path(root/arm,j)
            paid = check_first(path,j,codes[arm][key(j)])
            info = paid['result']['info']
            require(info['partial_collection'] and info['pool_max']==j['boxes'] and
                    max(info['iterations'],info['evaluations'])<=cfg['freight_iterations'],path)
    return cfg,dict(source={n:source(n) for n in ('run_fair','locked_repair','repair_search')},
                    plan=sha(root/'plan.json'),paid=sha(root/'paid.json'),
                    depth=repair_search.DEPTH,margin=repair_search.MARGIN,
                    order='Alternate same-policy blocks of three, reverse all jobs in second arm')


def solve(root,arm,j):
    dest = route(root,arm,j)
    require(not dest.exists(),dest)
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    first,code = None,None
    if j['policy']=='sequential':
        code = read(root/'paid.json')[arm][key(j)]
        first = check_first(caps.first_path(root/arm,j),j,code)
    else:
        require(j['policy']=='joint',j['key'])
    charge = first['wall'] if first else 0.
    start = process_time()
    rec = repair_search.schedule(p) if first is None else locked_repair.schedule(p,first)
    cpu = process_time()-start
    caps.save(dest,dict(job=j,arm=arm,cpu=cpu,first_sha256=code,first_seconds=charge,**rec))
    # The gate monitors the current wave. The full charged elapsed time is in the record.
    return dict(key=j['key'],wall=rec['wall']-charge,cpu=cpu,cutoff=rec['cutoff'],sha256=sha(dest))


def run(root,resume=False):
    cfg,parameters = settings(root)
    if not resume:
        for arm in ARMS:
            (root/arm/'routes').mkdir()
        caps.save(root/'dispatch.json',parameters)
    require(read(root/'dispatch.json')==parameters,'Changed scheduling protocol')
    fair_panel.waves(root,'dispatch',cfg,solve,resume)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.root,args.resume)
