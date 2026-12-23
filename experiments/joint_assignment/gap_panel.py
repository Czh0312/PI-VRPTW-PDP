"""V5 paired control under partial pickup. Keep the original 180 keys fixed."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from tools.data.build_jakarta_v2 import rows
from . import acceptance_search, compare_collection
from .acceptance_panel import caps, check_first, instance, read, require, sha, source, threads
from .compare_collection import ARCHIVE, route

PARTIAL = ARCHIVE.parent/'m6_partial_20261217'
REFERENCE = 'a3baf6bfcd05e9eae09955957b4da8d8573338766fb023c07a715aa2a7eecf66'
CONTROL = ('sequential','joint')


def plan():
    base = compare_collection.plan()
    require(sha(PARTIAL/'evidence/files.json')==REFERENCE, 'Unknown partial study')
    files = read(PARTIAL/'evidence/files.json')
    require(sha(PARTIAL/'audit/pairs.csv')==files['audit/pairs.csv'], 'Changed membership')
    panel = read(ARCHIVE/'panel.json')['tasks']
    jobs = [j for j in panel if j['orders']==50 and j['scenario'] in ('strict','mixed')
            and j['policy'] in CONTROL]
    keys = {j['key'] for j in jobs if j['policy']=='joint'}
    cohort = [r for r in rows(PARTIAL/'audit/pairs.csv') if r['key'] in keys
              and r['previous_loss']=='1' and r['against_sequential_v5']=='loss']
    require(len(jobs)==560 and len(keys)==280 and
            Counter(r['scenario'] for r in cohort)=={'strict':86,'mixed':94}, 'Panel drift')
    require(all(1<=int(j['case'][-2:])<=7 and j['seconds']==6 and j['seed']==42 for j in jobs), 'Development only')
    return dict(base,tasks=jobs,arms=list(CONTROL),partial_collection=True,previous=REFERENCE,
                cohort=sorted(r['key'] for r in cohort),launcher=source('gap_panel'))


def problem(j):
    return instance(j).with_options(partial_collection=True)


def freight(root,j):
    rec = caps.transport(problem(j),j,root)
    path = caps.first_path(root,j)
    code = sha(path)
    check_first(path,j,code)
    require(rec['result']['info']['partial_collection'],path)
    return path.stem,code


def solve(root,j,code):
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    first = check_first(caps.first_path(root,j),j,code) if j['policy']=='sequential' else None
    rec = acceptance_search.schedule(p,j['policy'],first)
    if first:
        rec['first_sha256'] = code
    rec['result']['info']['partial_collection'] = True
    dest = route(root,j['policy'],j)
    require(not dest.exists(), dest)
    caps.save(dest, dict(job=j,repeat=1,**rec))
    return j['policy'],rec['result']['info']['status'],rec['wall'] > j['seconds']


def collect(futures):
    counts = Counter()
    try:
        for i,future in enumerate(as_completed(futures),1):
            arm,status,late = future.result()
            counts[arm,status] += 1
            counts['late'] += late
            if i%70==0 or i==len(futures):
                print(i,dict(counts),flush=True)
    except Exception:
        for f in futures:
            f.cancel()
        raise


def run(root,resume):
    cfg = plan()
    if resume:
        require(read(root/'plan.json')==cfg, 'Plan changed')
    else:
        root.mkdir(parents=True,exist_ok=False)
        caps.save(root/'plan.json',cfg)
    jobs = cfg['tasks']
    for arm in CONTROL:
        route(root,arm,jobs[0]).parent.mkdir(parents=True,exist_ok=resume)
    (root/'transport').mkdir(exist_ok=resume)
    threads()
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        first = [pool.submit(freight,root,j) for j in jobs if j['cap']==j['boxes'] and j['policy']=='sequential']
        codes = dict(f.result() for f in first)
        require(len(codes)==70,'Missing paid assignments')
        if (root/'freight.json').exists():
            require(read(root/'freight.json')==codes,'Changed paid decisions')
        else:
            caps.save(root/'freight.json',codes)
        print(len(codes),'freight decisions',flush=True)
        pending = []
        for i in range(0,len(jobs),2):
            pair = jobs[i:i+2]
            for j in (pair if i%4==0 else pair[::-1]):
                path = route(root,j['policy'],j)
                if path.exists():
                    require(resume and read(path)['job']==j,path)
                    continue
                code = codes[caps.first_path(root,j).stem] if j['policy']=='sequential' else None
                pending.append(pool.submit(solve,root,j,code))
        collect(pending)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.root,args.resume)
