"""V5 acceptance. Two original results per task, one three-worker pool, no best-of-two."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from . import acceptance_panel as panel, acceptance_search, stable_search
from .acceptance_panel import caps, check_first, instance, read, require, sha, source

# Development decision rule. Report individual losses even if a group passes.
GATES = [
    'all_initial_and_final_solutions_feasible_and_replayed',
    'all_charged_times_and_iterations_within_budget',
    'same_initial_assignment_objective_and_final_timetable_across_repeats',
    'joint_no_more_expensive_than_either_policy_by_scenario_size_and_cap_each_repeat',
    'no_persistent_joint_losses_on_original_tight_50_panel',
]


def plan(folder):
    tasks = panel.panel()
    require(read(folder/'panel.json') == tasks, 'Changed panel')
    codes = read(folder/'freight.json')
    require(len(codes) == 315, 'Missing freight decisions')
    for j in panel.first_jobs(tasks):
        path = caps.first_path(folder,j)
        code = codes[path.stem]
        if path.stem in tasks['archived']:
            require(code == tasks['archived'][path.stem]['sha'], path)
        check_first(path,j,code)
    return dict(panel=sha(folder/'panel.json'),first=sha(folder/'freight.json'),
                workers=panel.WORKERS,threads=1,seed=42,seconds=6,iterations=100000,
                repeats=['forward','reverse'],tasks_per_repeat=len(tasks['tasks']),
                alns_steps=stable_search.ALNS_STEPS,finalists=stable_search.FINALISTS,
                exchanges=stable_search.EXCHANGES,gates=GATES,epsilon=1e-6,
                source={n:source(n) for n in ('acceptance_search','run_acceptance')})


def route(root,rep,job):
    return root/f'v5_{rep}'/'routes'/(job['key']+'.json')


def solve(root,rep,j,code):
    p = instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    first = check_first(caps.first_path(root,j),j,code) if j['policy']=='sequential' else None
    data = acceptance_search.schedule(p,j['policy'],first)
    if first:
        data['first_sha256'] = code
    dest = route(root,rep,j)
    require(not dest.exists(),dest)
    caps.save(dest,dict(job=j,repeat=rep,**data))
    return data['result']['info']['status'], data['wall'] > j['seconds']


def run(root,resume):
    config = plan(root)
    if resume:
        require(read(root/'plan.json') == config, 'Acceptance plan changed')
    else:
        require(not (root/'plan.json').exists(), 'Use a fresh folder')
        caps.save(root/'plan.json',config)
    jobs,codes = read(root/'panel.json')['tasks'],read(root/'freight.json')
    panel.threads()
    with ProcessPoolExecutor(max_workers=config['workers']) as pool:
        for rep in (1,2):
            route(root,rep,jobs[0]).parent.mkdir(parents=True,exist_ok=resume)
            futures = []
            for j in (jobs if rep==1 else reversed(jobs)):
                path = route(root,rep,j)
                if path.exists():
                    saved = read(path)
                    require(resume and saved['job']==j and saved['repeat']==rep and 'result' in saved,path)
                    continue
                code = codes[caps.first_path(root,j).stem] if j['policy']=='sequential' else None
                futures.append(pool.submit(solve,root,rep,j,code))
            counts = Counter()
            print('Repeat',rep,'pending',len(futures),flush=True)
            try:
                for i,f in enumerate(as_completed(futures),1):
                    status,late = f.result()
                    counts[status] += 1
                    counts['over'] += late
                    if i%180 == 0 or i==len(futures):
                        print(rep,i,dict(counts),flush=True)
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
