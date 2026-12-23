"""Paired follow-up on unstable development runs. Never alter or replace panel scores."""
import argparse
from pathlib import Path
from threading import active_count

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_fair, audit_panel_acceptance as audit, fair_panel, panel_acceptance as launcher
from . import panel_search, recovery_seed
from .audit_gap import check_first, csv
from .audit_stable_freight import seal, timings
from .common import EPS
from .gap_panel import ARCHIVE, caps, problem, read, require, route, sha, source

PANEL = ARCHIVE.parent/'m6_joint_panel_20261218'
EXTENDED = 1.8


def settings():
    cfg = launcher.plan()
    index = read(PANEL/'evidence/files.json')
    for item in ('plan.json', 'audit/runs.csv', 'audit/pairs.csv'):
        require(sha(PANEL/item)==index[item], item)
    require(cfg == read(PANEL/'plan.json') and recovery_seed.SEED_TIME==.64, 'Panel drift')
    issues = {t['key'] for t in rows(PANEL/'audit/runs.csv') if t['late']=='1' or t['cutoff']=='1'}
    issues.update(t['key'] for t in rows(PANEL/'audit/pairs.csv')
                  if any(t[f]=='0' for f in ('same_final', 'same_start', 'same_work')))
    tasks = [t for t in cfg['tasks'] if t['key'] in issues]
    require(tasks and len(tasks)==len(issues), 'Expected unstable fresh solves only')
    return dict(cfg, tasks=tasks, original_seconds=recovery_seed.SEED_TIME, seed_seconds=EXTENDED,
                reference=sha(PANEL/'evidence/files.json'), launcher=source('recheck_panel_time'))


def payment(arm, j, p):
    if j['policy'] != 'sequential':
        return None, None
    first, code = check_first(PANEL/arm, j, p)
    name = caps.first_path(Path(arm), j).as_posix()
    require(code == read(PANEL/'evidence/files.json')[name] and first['arm']==arm, j['key'])
    return first, code


def solve(root, arm, j):
    p = problem(j)
    first, code = payment(arm, j, p)
    dest = route(root, arm, j)
    require(not dest.exists() and active_count()==1, 'A fresh single-threaded worker is required')
    with launcher.isolated():
        # Both V5 variants read this setting at call time. Keep the total
        # budget, generator, number of attempts and the solver code unchanged.
        saved = recovery_seed.SEED_TIME
        try:
            recovery_seed.SEED_TIME = EXTENDED
            rec = panel_search.schedule(p.with_options(free_assignment=True, pool_max=j['cap']), j['policy'], first)
        finally:
            recovery_seed.SEED_TIME = saved
    extra = dict(first_sha256=code) if first else {}
    caps.save(dest, dict(arm=arm, job=j, seed_seconds=EXTENDED, **extra, **rec))
    return dict(key=j['key'], sha256=sha(dest), wall=rec['wall']-rec['first_seconds'],
                cpu=rec['cpu'], cutoff=rec['cutoff'])


def run(root, resume=False):
    cfg = settings()
    if not resume:
        root.mkdir(parents=True, exist_ok=False)
        for arm in cfg['arms']:
            (root/arm/'routes').mkdir(parents=True)
        caps.save(root/'plan.json', cfg)
    require(read(root/'plan.json')==cfg, 'Retest drift')
    fair_panel.waves(root, 'dispatch', cfg, solve, resume)


def replay(root, check=False):
    cfg = settings()
    require(cfg == read(root/'plan.json') and len(list(root.glob('*/routes/*.json')))==2*len(cfg['tasks']), root)
    data, pairs, index = [], [], {}
    panel = read(PANEL/'evidence/files.json')
    for j in cfg['tasks']:
        p, k = problem(j), j['key']
        pair = dict(key=k, case=j['case'], scenario=j['scenario'], orders=j['orders'], cap=j['cap'], policy=j['policy'])
        for a in cfg['arms']:
            before, after = route(PANEL, a, j), route(root, a, j)
            require(sha(before)==panel[before.relative_to(PANEL).as_posix()], before)
            original, rec = read(before), read(after)
            require(rec['seed_seconds']==cfg['seed_seconds'], k)
            first, code = payment(a, j, p)
            old, new = (audit.run_record(item, j, a, p, cfg, first, code) for item in (original, rec))
            def seed_fields(item):
                log = item['prefix']['construction']
                return dict(reason=log.get('timeout', ''), attempts=sum(log['attempts']), planned=sum(log['planned']),
                            seconds=item['prefix']['result']['info']['dispatch']['seed_wall'])
            fields = dict(key=k, arm=a, scenario=j['scenario'], orders=j['orders'], pct=j['labels'][0],
                          policy=j['policy'], same_as_old=int(new['final_id']==old['final_id']),
                          change=new['cost']-old['cost'] if new['feasible'] and old['feasible'] else None)
            for name, metrics, item in (('old', old, original), ('new', new, rec)):
                fields.update({name+'_'+f: metrics[f] for f in
                               ('wall', 'cutoff', 'late', 'feasible', 'cost', 'start_id', 'work_id', 'final_id')})
                fields.update({name+'_seed_'+f: v for f, v in seed_fields(item).items()})
            data.append(fields)
            pair.update({a+'_'+f: fields[f] for f in ('old_cost', 'new_cost', 'old_cutoff', 'new_cutoff', 'new_wall',
                                                      'new_work_id', 'new_start_id', 'new_final_id')})
            index[a, k] = dict(sha256=sha(after), wall=rec['wall']-rec['first_seconds'], cpu=rec['cpu'], cutoff=rec['cutoff'])
        for field in ('work_id', 'start_id', 'final_id'):
            pair['same_'+field] = int(bool(pair['forward_new_'+field]) and
                                        pair['forward_new_'+field]==pair['reverse_new_'+field])
        pairs.append(pair)
    logs = audit_fair.check_waves(root, cfg, 'dispatch', index)
    stats = dict(cases=len(pairs), n=len(data), seconds=timings([t['new_wall'] for t in data]),
                 old_cut=sum(t['old_cutoff'] for t in data), cut=sum(t['new_cutoff'] for t in data),
                 late=sum(t['new_late'] for t in data), feasible=sum(t['new_feasible'] for t in data),
                 same_work=sum(t['same_work_id'] for t in pairs), same_start=sum(t['same_start_id'] for t in pairs),
                 same_final=sum(t['same_final_id'] for t in pairs),
                 changed=sum(not t['same_as_old'] for t in data),
                 cost_changes=sum(t['change'] is not None and abs(t['change'])>EPS for t in data))
    tables = {'runs.csv': csv(data), 'pairs.csv': csv(pairs), 'admission.csv': csv(logs),
              'stability.json': json_bytes(stats)}
    seal(root, tables, ('recheck_panel_time', 'audit_panel_acceptance', 'audit_acceptance', 'audit_routes',
                        'audit_fair', 'audit_stable_freight'), check)
    print(stats, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--resume', action='store_true')
    group.add_argument('--check', action='store_true')
    group.add_argument('--audit', action='store_true')
    args = parser.parse_args()
    if not args.check and not args.audit:
        run(args.root, args.resume)
    replay(args.root, args.check)
