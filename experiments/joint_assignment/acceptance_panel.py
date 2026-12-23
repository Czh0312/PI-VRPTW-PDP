"""V5 acceptance, development only. Build and charge one freight decision per input."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import os
from pathlib import Path

from . import compare_search
from .compare_search import BASE, V3, caps, check_first, read, reference, require, sha, source
from .strict_experiment import DATA, instance, phase5, rows

LEVELS = ('strict', 'tight', 'mixed')
SIZES = (7, 20, 50)
WORKERS = 3


def panel():
    previous = compare_search.spec()  # Re-check V1 inputs, solver and V4b / V5 freight references.
    templates = {(j['scenario'], j['orders']): j for j in read(BASE/'plan.json')['tasks']
                 if j['policy'] == 'sequential' and j['labels'] == [100]}
    cases, tasks, archived = [], [], {}
    hashes = reference()
    for r in rows(DATA/'case_index.csv'):
        level, n, boxes, case = r['scenario'], int(r['orders']), int(r['boxes']), r['case']
        if level not in LEVELS:
            continue
        require(r['split'] == 'development' and 1 <= int(case[-2:]) <= 7 and
                boxes == (n + n//5 if level == 'mixed' else n), case)
        cases.append((level, case))
        ref = templates[level, n]
        name = f'{level}_{case}'
        path = f'transport/{name}.json'
        if path in hashes:
            archived[name] = dict(archive=BASE.name, path=path, sha=hashes[path])
        elif level == 'tight' and n == 50:
            archived[name] = dict(archive=V3.name, **previous['first'][case])
        for cap, labels in caps.caps(boxes).items():
            for policy in phase5.POLICIES:
                tasks.append(dict(ref, key=f'{name}_{cap}_{policy}', case=case, policy=policy, cap=cap,
                                  boxes=boxes, labels=labels, file=r['file'], sha256=r['sha256'],
                                  radius=float(r['min_original_offsite_km'])))
    expected = {(s, f'CS{h}_{n:03d}_R0{r}') for s in LEVELS for h in range(1,6)
                for n in SIZES for r in range(1,8)}
    require(set(cases) == expected and len(cases) == 315 and len(archived) == 165 and
            len(tasks) == len({j['key'] for j in tasks}) == 3780, 'Acceptance scope')
    return dict(workers=WORKERS, threads=1, seed=42, seconds=6, iterations=100000,
                source=source('acceptance_panel'), archived=archived, tasks=tasks,
                solver=previous['source'], python=previous['python'], platform=previous['platform'],
                machine=previous['machine'])


def threads():
    for name in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','VECLIB_MAXIMUM_THREADS','MKL_NUM_THREADS'):
        os.environ[name] = '1'


def freight(root, job, ref):
    path = caps.first_path(root, job)
    p = instance(job)
    if ref:
        src = BASE.parent/ref['archive']/ref['path']
        require(sha(src) == ref['sha'], src)
        if not path.exists():
            with path.open('xb') as f:
                f.write(src.read_bytes())
        require(sha(path) == ref['sha'], path)
    data = caps.transport(p, job, root)
    code = sha(path)
    if data['result']['feasible']:
        check_first(path, job, code)
    return path.stem, code, data['result']['info']['status']


def first_jobs(spec):
    return [j for j in spec['tasks'] if j['policy'] == 'sequential' and j['labels'] == [100]]


def prepare(root, resume):
    spec = panel()
    if resume:
        require(read(root/'panel.json') == spec, 'Freight panel changed')
    else:
        root.mkdir(parents=True, exist_ok=False)
        caps.save(root/'panel.json', spec)
    (root/'transport').mkdir(exist_ok=resume)
    threads()
    counts, codes = Counter(), {}
    with ProcessPoolExecutor(max_workers=WORKERS) as pool:
        tasks = [pool.submit(freight,root,j,spec['archived'].get(caps.first_path(root,j).stem))
                 for j in first_jobs(spec)]
        for i, future in enumerate(as_completed(tasks),1):
            name, code, status = future.result()
            codes[name] = code
            counts[status] += 1
            if i%45 == 0:
                print(i, dict(counts), flush=True)
    require(len(codes) == 315, 'Missing freight plans')
    path = root/'freight.json'
    if path.exists():
        require(codes == read(path), 'Freight records changed')
    else:
        caps.save(path, codes)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    prepare(args.folder,args.resume)
