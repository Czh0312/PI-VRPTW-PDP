"""Repeat changed and time-sensitive pairs separately, never select the better run."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import compare_collection as trial
from .audit_collection import audit_arm, csv, json_bytes, output_files, pair, reference, rows, stats
from .common import EPS
from .compare_collection import ARCHIVE, ARMS, instance, plan, read, require, route, sha, source

PRIMARY = ARCHIVE.parent/'m6_partial_20261217'
MANIFEST = 'a3baf6bfcd05e9eae09955957b4da8d8573338766fb023c07a715aa2a7eecf66'


def scope():
    require(sha(PRIMARY/'evidence/files.json')==MANIFEST, 'Primary archive changed')
    hashes = read(PRIMARY/'evidence/files.json')
    for f in ('plan.json','audit/runs.csv','audit/pairs.csv'):
        require(sha(PRIMARY/f)==hashes[f],f)
    config = plan()
    require(config==read(PRIMARY/'plan.json'), 'Solver drift')
    runs = rows(PRIMARY/'audit/runs.csv')
    pairs = rows(PRIMARY/'audit/pairs.csv')
    timed = {r['key'] for r in runs if r['cutoffs'] or r['seed_timeout'] or r['initial_feasible']=='0'}
    keys = timed | {r['key'] for r in pairs if r['same_final']=='0' or r['full_matches_v5']=='0'
                    or r['uses_partial']=='1' or r['result']!='tie'}
    # Reverse the entire submission order, preserving both paired arms.
    tasks = [(a,j) for i,j in enumerate(config['tasks']) if j['key'] in keys
             for a in (ARMS if i%2==0 else ARMS[::-1])][::-1]
    require(len(timed)==46 and len(keys)==120 and len(tasks)==240, 'Diagnostic panel')
    spec = dict(primary=MANIFEST, tasks=[(a,j['key']) for a,j in tasks],
                sources={n:source(n) for n in ('recheck_collection','audit_collection')})
    return config, spec, tasks, timed, {r['key']:r for r in pairs}


def main(root,check):
    config,spec,tasks,timed,before = scope()
    output_files(root,{'plan.json':json_bytes(spec)},check)
    if not check:
        trial.threads()
        for a in ARMS:
            route(root,a,tasks[0][1]).parent.mkdir(parents=True)
        with ProcessPoolExecutor(max_workers=config['workers']) as pool:
            futures = [pool.submit(trial.solve,root,a,j) for a,j in tasks]
            for i,f in enumerate(futures,1):
                f.result()
                if i%60==0:
                    print(i,flush=True)
    old, outcomes = reference()
    runs, comparisons = [], []
    for j in {j['key']:j for _,j in tasks}.values():
        p = instance(j)
        key = j['key']
        for a in ARMS:
            runs.append(audit_arm(root,a,j,p,config)[0])
        rec = pair(j,*runs[-2:],old,outcomes[key])
        prior = before[key]
        rec.update(timed_or_missing=int(key in timed),primary_result=prior['result'])
        for cost in ('left_cost','right_cost'):
            rec[cost+'_changed'] = int(rec[cost] is None or abs(rec[cost]-float(prior[cost]))>EPS)
        comparisons.append(rec)
    checks = dict(pairs=stats(comparisons),runs=len(runs),final=sum(r['final_replay'] for r in runs),
                  initial=sum(r['initial_feasible'] for r in runs),over_6=sum(not r['on_time'] for r in runs),
                  seed_timeouts=sum(bool(r['seed_timeout']) for r in runs),
                  cutoffs=sum(bool(r['cutoffs']) for r in runs),max_wall=max(r['wall'] for r in runs),
                  transitions=Counter(r['primary_result']+'_'+r['result'] for r in comparisons),
                  changed_full=sum(r['left_cost_changed'] for r in comparisons),
                  changed_partial=sum(r['right_cost_changed'] for r in comparisons))
    output_files(root/'audit',{'checks.json':json_bytes(checks),'pairs.csv':csv(comparisons),
                               'runs.csv':csv(runs)},check)
    hashes = {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
              if p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(root).parts}
    output_files(root/'evidence',{'files.json':json_bytes(hashes)},check)
    print(checks)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    main(args.folder,args.check)
