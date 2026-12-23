"""Separate timing stress test. Never replace either primary V7 measurement."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from tools.data.build_jakarta_v2 import rows, json_bytes
from . import audit_routes, route_search, run_routes
from .audit_routes import csv, output_files
from .gap_panel import caps, read, require, route, sha, source, threads
from .run_routes import ARMS, BASE, FULL

RESERVE = .50
PRIMARY = BASE.parent/'m6_joint_routes_20261217'


def plan():
    cfg = run_routes.plan()
    require(read(PRIMARY/'plan.json')==cfg,'V7 changed')
    labels = {r['key']:r for r in rows(FULL/'audit/combined.csv')}
    cases,hashes = {},{}
    for j in cfg['tasks']:
        key = j['key']
        reasons = set(['focus']) if key in cfg['focus'] else set()
        final_ids = set()
        for arm in ARMS:
            file = route(PRIMARY,arm,j)
            hashes[str(file.relative_to(PRIMARY))] = sha(file)
            rec = read(file)
            final_ids.add(rec['final_id'])
            if rec['wall']>=cfg['seconds']-RESERVE:
                reasons.add('time')
            if any(s['cutoff'] for s in rec['stages']):
                reasons.add('cutoff')
            historical = float(labels[key][arm+'_gap'])+float(labels[key]['seq'])
            if rec['result']['info']['objective']>historical+audit_routes.EPS:
                reasons.add('regression')
        if len(final_ids)>1:
            reasons.add('unstable')
        if reasons:
            cases[key] = sorted(reasons)
    return dict(cfg,tasks=[j for j in cfg['tasks'] if j['key'] in cases],reasons=cases,
                guard=source('guard_routes'),originals=hashes,margin=RESERVE)


def solve(root,arm,j):
    # Each child has an isolated interpreter. Only V7's stop changes; V6 keeps
    # its own clock and search parameters. Reset before reusing this child.
    previous = route_search.MARGIN
    try:
        route_search.MARGIN = RESERVE
        return run_routes.solve(root,arm,j)
    finally:
        route_search.MARGIN = previous


def run(root,resume):
    cfg = plan()
    if resume:
        require(read(root/'plan.json')==cfg,root)
    else:
        root.mkdir(parents=True,exist_ok=False)
        caps.save(root/'plan.json',cfg)
    threads()
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        for arm in ARMS:
            (root/arm/'routes').mkdir(parents=True,exist_ok=resume)
            jobs = cfg['tasks'] if arm=='forward' else cfg['tasks'][::-1]
            pending = [pool.submit(solve,root,arm,j) for j in jobs if not (resume and route(root,arm,j).exists())]
            late = 0
            for i,f in enumerate(as_completed(pending),1):
                valid,over = f.result()
                require(valid,'No solution')
                late += over
                if i%25==0 or i==len(pending):
                    print(arm,i,len(jobs),'late',late,flush=True)


def audit(root,check):
    cfg = plan()
    require(cfg==read(root/'plan.json'),root)
    inputs = audit_routes.verified_inputs()
    data,pairs = [],[]
    for arm in ARMS:
        require({p.stem for p in (root/arm/'routes').glob('*.json')}==set(cfg['reasons']),arm)
    for j in cfg['tasks']:
        runs,_,_,pair = audit_routes.inspect(root,j,cfg,inputs)
        for r in runs:
            old = read(route(PRIMARY,r['arm'],j))
            r.update(reasons='|'.join(cfg['reasons'][j['key']]),old_wall=old['wall'],
                     old_late=int(old['wall']>j['seconds']),old_cost=old['result']['info']['objective'],
                     same_primary=int(old['final_id']==r['final_id']))
        data.extend(runs)
        pairs.append(pair)
    output_files(root/'audit',{'runs.csv':csv(data),'pairs.csv':csv(pairs),
        'groups.csv':csv(list(audit_routes.groups(data))),
        'stability.json':json_bytes(audit_routes.summarize(pairs))},check)
    codes = {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
             if p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(root).parts}
    output_files(root/'evidence',{'files.json':json_bytes(codes),'audit.json':json_bytes(
        {n:source(n) for n in ('audit_routes','guard_routes','audit_full_load','audit_gap')})},check)
    print(len(data),'guard runs verified',flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--resume',action='store_true')
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    if not args.check:
        run(args.root,args.resume)
    audit(args.root,args.check)
