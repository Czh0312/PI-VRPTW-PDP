"""Pair mandatory and partial pickup under the same V5 joint search budget."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
import platform

from . import acceptance_search, strict_experiment
from .acceptance_panel import BASE, caps, instance, read, require, sha, source, threads

ARCHIVE = BASE.parent/'m6_strict_v5_acceptance_20261217'
LOCKS = {
    'panel.json': 'f1a860e4d1be690e7f7f683566844e31f9d63819ff30f693c800005a8ba7226b',
    'plan.json': '28a2035cd376dd6e2f78a9b82519c977b3dec05bd9cd82827c7c2711a744174b',
    'evidence/files.json': '1683443b2626d904631778e003f48de7e56686e94004ca70af625f11495dff9e',
}
ARMS = ('full', 'partial')


def plan():
    for name, code in LOCKS.items():
        require(sha(ARCHIVE/name) == code, name)
    panel, previous = read(ARCHIVE/'panel.json'), read(ARCHIVE/'plan.json')
    # Revalidate the development release, including the distance matrices.
    release = strict_experiment.plan(BASE, 3)
    modules = {**panel['solver'], **previous['source']}
    # compare_search is the old experiment launcher. No calls to it here.
    del modules['compare_search']
    for name, code in modules.items():
        require(source(name) == code, name)
    jobs = [j for j in panel['tasks'] if j['policy'] == 'joint']
    expected = {(s,n,k):35 for s in ('strict','tight','mixed')
                for n in (7,20,50) for k in (100,80,60,50)}
    require(Counter((j['scenario'],j['orders'],j['labels'][0]) for j in jobs) == expected
            and len({j['key'] for j in jobs}) == 1260
            and all(1 <= int(j['case'][-2:]) <= 7 for j in jobs), 'Development panel')
    limits = {k:previous[k] for k in ('workers','threads','seed','seconds','iterations',
                                     'alns_steps','finalists','exchanges','epsilon')}
    return dict(**limits, archive=LOCKS, input_sha256=release['input_sha256'],
                source=release['source'], modules=dict(modules,compare_collection=source('compare_collection')),
                python=platform.python_version(), platform=platform.system(), machine=platform.machine(),
                arms=list(ARMS), tasks=jobs)


def route(root, arm, job):
    return root/arm/'routes'/(job['key']+'.json')


def solve(root, arm, j):
    p = instance(j).with_options(pool_max=j['cap'], free_assignment=True, partial_collection=arm=='partial')
    data = acceptance_search.schedule(p, 'joint', None)
    info = data['result']['info']
    info['partial_collection'] = p.partial_collection
    path = route(root, arm, j)
    require(not path.exists(), path)
    caps.save(path, dict(job=j, repeat=1, arm=arm, **data))
    return arm, info['status'], data['wall'] > j['seconds']


def run(root, resume):
    config = plan()
    if resume:
        require(read(root/'plan.json') == config, 'Changed configuration or source')
    else:
        root.mkdir(exist_ok=False, parents=True)
        caps.save(root/'plan.json', config)
    jobs = config['tasks']
    for arm in ARMS:
        route(root,arm,jobs[0]).parent.mkdir(parents=True, exist_ok=resume)
    threads()
    with ProcessPoolExecutor(max_workers=config['workers']) as pool:
        futures = []
        for i, j in enumerate(jobs):
            for arm in (ARMS if i%2==0 else ARMS[::-1]):
                path = route(root,arm,j)
                if path.exists():
                    saved = read(path)
                    require(resume and saved['arm']==arm and saved['job']==j and 'result' in saved, path)
                    continue
                futures.append(pool.submit(solve,root,arm,j))
        counts = Counter()
        print('Pending',len(futures),flush=True)
        try:
            for i, f in enumerate(as_completed(futures),1):
                arm, status, late = f.result()
                counts[arm, status] += 1
                counts['late'] += late
                if i%180 == 0 or i==len(futures):
                    print(i,dict(counts),flush=True)
        except Exception:
            for f in futures:
                f.cancel()
            raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.folder,args.resume)
