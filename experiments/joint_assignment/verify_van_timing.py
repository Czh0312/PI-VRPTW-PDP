"""Independent V8 stability check. Preserve both original timed observations."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import os
from pathlib import Path
from time import perf_counter, sleep

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_vans, run_vans
from .audit_vans import csv, output_files
from .gap_panel import caps, read, require, route, sha, source, threads
from .run_vans import ARMS, BASE, V7, joint_key

WAIT_LIMIT = 60
BATCH = 6


def stable(pair):
    return (not int(pair['late']) and not int(pair['cutoff']) and
            all(int(pair[p+'_same_'+v]) for p in ('joint','sequential') for v in ('cost','final','work')))


def plan(primary):
    cfg = run_vans.plan()
    require(read(primary/'plan.json')==cfg,'Changed primary solver')
    manifest = primary/'evidence/files.json'
    files = read(manifest)
    for name in ('audit/pairs.csv','audit/runs.csv','plan.json'):
        require(sha(primary/name)==files[name],name)
    pairs = rows(primary/'audit/pairs.csv')
    require(len(pairs)==280 and {r['key'] for r in pairs}=={joint_key(j) for j in cfg['tasks']},primary)
    exceptions = sorted(r['key'] for r in pairs if not stable(r))
    selected = set(cfg['targets'])|set(exceptions)
    return dict(primary=sha(manifest),code=source('verify_van_timing'),exceptions=exceptions,
                targets=cfg['targets'],tasks=[j for j in cfg['tasks'] if joint_key(j) in selected],
                workers=cfg['workers'],batch=BATCH,pause=cfg['pause'],load_limit=16.0,
                wait_limit=WAIT_LIMIT,arms=list(ARMS))


def run(primary,root):
    cfg = plan(primary)
    threads()
    root.mkdir(parents=True,exist_ok=False)
    caps.save(root/'plan.json',cfg)
    codes = read(BASE/'evidence/files.json')
    logs = []
    for arm in ARMS:
        (root/arm/'routes').mkdir(parents=True)
        jobs = cfg['tasks'] if arm=='forward' else cfg['tasks'][::-1]
        with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
            for offset in range(0,len(jobs),BATCH):
                batch = jobs[offset:offset+BATCH]
                # Sleep between groups, never after any solver's clock starts.
                start = perf_counter()
                initial = os.getloadavg()[0]
                if logs:
                    sleep(cfg['pause'])
                while os.getloadavg()[0]>cfg['load_limit'] and perf_counter()-start<WAIT_LIMIT:
                    sleep(min(3.,max(0.,WAIT_LIMIT-(perf_counter()-start))))
                load = os.getloadavg()[0]
                tick = perf_counter()
                futures = []
                for j in batch:
                    code = codes[caps.first_path(Path(),j).as_posix()] if j['policy']=='sequential' else None
                    futures.append(pool.submit(run_vans.solve,root,arm,j,code))
                times = [f.result() for f in futures]
                logs.append(dict(arm=arm,keys=[j['key'] for j in batch],load_before=initial,
                                 load_launch=load,wait=tick-start,elapsed=perf_counter()-tick,
                                 peak=max(t for t,c in times),cutoffs=sum(c for t,c in times)))
                caps.save(root/'admission.json',dict(batches=logs))
                print(arm,offset+len(batch),len(jobs),'load',round(load,2),'wait',round(tick-start,2),
                      'max',round(logs[-1]['peak'],4),'cuts',logs[-1]['cutoffs'],flush=True)


def verify(primary,root,check):
    cfg = plan(primary)
    require(cfg==read(root/'plan.json'),'Changed recheck cohort')
    panel = read(primary/'plan.json')
    jobs = {j['key']:j for j in cfg['tasks']}
    logs = read(root/'admission.json')['batches']
    for arm in ARMS:
        expected = list(jobs) if arm=='forward' else list(jobs)[::-1]
        require({p.stem for p in (root/arm/'routes').glob('*.json')}==set(jobs) and
                [k for b in logs if b['arm']==arm for k in b['keys']]==expected,arm)
    def index(name):
        return {(r['key'],r['arm']):r for r in rows(V7/'audit'/name)}
    releases = (read(V7/'evidence/files.json'),read(BASE/'evidence/files.json'),read(BASE/'plan.json'),
                index('runs.csv'),index('locked.csv'))
    runs,detail,pairs = [],[],[]
    history = {(r['key'],r['arm']):r for r in rows(primary/'audit/runs.csv')}
    for k,j in jobs.items():
        if j['policy']!='joint':
            continue
        sj = jobs[k.removesuffix('joint')+'sequential']
        entries,comparison,pair,_,_ = audit_vans.compare(root,panel,j,sj,releases)
        for r in entries:
            prev = history[r['key'],r['arm']]
            r.update(prior_wall=float(prev['wall']),prior_cutoff=int(prev['cutoff']),
                     same_prior=int(prev['final_id']==r['final_id']),
                     difference=r['objective']-float(prev['objective']))
        pair['matches_prior_complete'] = int(all(r['same_prior'] for r in entries
                                               if not r['prior_cutoff'] and r['prior_wall']<=panel['seconds']))
        pair['verified'] = int(stable(pair) and pair['matches_prior_complete'])
        runs.extend(entries)
        detail.extend(comparison)
        pairs.append(pair)
    data = {(r['arm'],r['key']):r for r in runs}
    for i,b in enumerate(logs):
        selected = [data[b['arm'],k] for k in b['keys']]
        require(0<len(selected)<=BATCH and b['peak']==max(r['wall'] for r in selected) and
                b['cutoffs']==sum(r['cutoff'] for r in selected) and
                (not i or b['wait']>=cfg['pause']) and
                (b['load_launch']<=cfg['load_limit'] or b['wait']>=WAIT_LIMIT) and
                b['elapsed']>=max(r['wall']-r['first_seconds'] for r in selected),b)
    require(len(pairs)==len({joint_key(j) for j in cfg['tasks']}) and len(runs)==4*len(pairs),root)
    totals = dict(pairs=len(pairs),runs=len(runs),late=sum(r['late'] for r in runs),
                  cutoff=sum(r['cutoff'] for r in runs),max_wall=max(r['wall'] for r in runs),
                  wait=sum(b['wait'] for b in logs),elapsed=sum(b['elapsed'] for b in logs),
                  over_load=sum(b['load_launch']>cfg['load_limit'] for b in logs),
                  same_joint=sum(r['joint_same_final'] for r in pairs),
                  same_locked=sum(r['sequential_same_final'] for r in pairs),
                  primary_exceptions=len(cfg['exceptions']),verified=sum(r['verified'] for r in pairs),
                  changed_after_complete=sum(not r['matches_prior_complete'] for r in pairs),
                  changed_after_cutoff=sum(not r['same_prior'] and r['prior_cutoff'] for r in runs))
    # Original results remain intact. A single disagreement on a completed
    # primary run still counts against agreement, even when both rechecks tie.
    totals['covered'] = 280-len(pairs)+totals['verified']
    output_files(root/'audit',{'runs.csv':csv(runs),'pairs.csv':csv(pairs),'comparisons.csv':csv(detail),
                               'stability.json':json_bytes(totals)},check)
    files = {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
             if p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(root).parts}
    output_files(root/'evidence',{'files.json':json_bytes(files)},check)
    print(totals,flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('primary',type=Path)
    parser.add_argument('root',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    if not args.check:
        run(args.primary,args.root)
    verify(args.primary,args.root,args.check)
