"""V14 final panel, identical delay tests and a paired terminal-reserve ablation."""
import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager, ExitStack
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes
from . import (audit_v14 as audit, report_v14 as report, run_v12 as protocol, run_v14 as original,
               v14_boundary as boundary, v14_final as final, v14_pressure as load)
from .audit_gap import csv
from .audit_stable_freight import seal
from .gap_panel import caps, problem, read, require, sha, source, threads
from .v13_search import bindings

MODULES = ('v14_final_check', 'report_v14', *audit.MODULES)
ordinary_limits = audit.deadlines
pressure_worker = load.worker
VERSIONS = ('V14', 'V14-final')


def deadlines(raw, cfg):
    """All other cases, including the two independent controls, use the original verifier."""
    j = raw['job']
    if (j['policy'], j['orders'], j['scenario']) != ('joint', 50, 'tight'):
        return ordinary_limits(raw, cfg)
    core, t0, key = raw['core'], raw['origin'], j['key']
    plan = cfg['reserves']
    require(cfg['version'] == 'V14-final' and plan['pending_tight50'] == .10
            and cfg['seconds'] == j['seconds'] == 6 and raw['released'] == 0.
            and cfg['margin'] == plan['export'] == plan['final_only'] == plan['final'] == .15
            and raw['begin'] <= t0 < raw['end'] and t0+raw['wall'] <= raw['end']+.001
            and 0 < raw['cpu'] <= raw['wall']+.01, key)
    passes = sum(not t['reused'] for t in core['candidates'])
    require(1 <= passes <= 3, key)
    wanted = [(name, 5.25, 5.25) for name in ('dispatch', 'proposal', 'locked') if name != 'locked' or core['locked']]
    wanted.extend(('polish', 5.85-.10*i, 5.85-.15*i) for i in range(passes-1, -1, -1))
    previous, events = t0, []
    for item, (name, limit, old) in zip(raw['protection'], wanted, strict=True):
        require(item['stage'] == name and item['slot'] is None and abs(item['stop']-t0-limit) < 1e-5
                and previous <= item['begin'] <= item['end'] <= t0+raw['wall']+.001
                and (item['end'] < item['stop'] or item['cutoff']) and (not item['cutoff'] or raw['cutoff']), key)
        previous = item['end']
        # Same nominal V13 column as the main V14 event table.
        nominal = old-.15 if name == 'polish' else old
        events.append(dict(arm=raw['arm'], key=key, policy='joint', stage=name, slot=None,
                           start=item['begin']-t0, end=item['end']-t0, limit=limit,
                           duration=item['end']-item['begin'], cutoff=int(item['cutoff']),
                           nominal=nominal, beyond=max(0., item['end']-t0-nominal)))
    return events


def delayed(*args):
    # This function is pickled into each pressure worker, not just the controller.
    with bindings((load, 'run', final)):
        return pressure_worker(*args)


@contextmanager
def check_final():
    with bindings((audit, 'deadlines', deadlines), (audit, 'MODULES', MODULES), (audit, 'run', final),
                  (load, 'run', final), (load, 'worker', delayed), (report, 'run', final)):
        yield


def settings():
    base = boundary.settings()
    return dict(final.settings(), tasks=base['tasks'], workers=2, variants=list(VERSIONS),
                target=base['target'], historical=base['historical'], driver=source('v14_final_check'),
                pause=source('v14_boundary'))


def paired(job, arm, lane, name, target):
    # Both variants retain the same 150 ms for export. Only pending time changes.
    with bindings((boundary, 'run', final if name == VERSIONS[1] else original)):
        raw = boundary.worker(job, arm, lane, 'extra_final', target)
    return dict(raw, variant=name)


def experiment(root):
    cfg = settings()
    root.mkdir(parents=True, exist_ok=False)
    caps.save(root/'plan.json', cfg)
    threads()
    ctx = protocol.mp.get_context('spawn')
    barrier = ctx.Barrier(2)
    with ExitStack() as stack:
        pools = [stack.enter_context(ProcessPoolExecutor(1, mp_context=ctx, initializer=protocol.initialise,
                                                        initargs=(barrier,))) for _ in range(2)]
        for arm in protocol.ARMS:
            names = VERSIONS if arm == 'forward' else VERSIONS[::-1]
            jobs = [p.submit(paired, cfg['tasks'][0], arm, i, name, cfg['target'])
                    for i, (p, name) in enumerate(zip(pools, names))]
            (root/arm).mkdir()
            for name, job in zip(names, jobs):
                caps.save(root/arm/(name+'.json'), job.result())


def replay_boundary(root, check=False):
    cfg, base = settings(), original.settings()
    job, = cfg['tasks']
    require(read(root/'plan.json') == cfg, root)
    reference = audit.history()[0]['forward', job['key']]
    records = []
    for arm in protocol.ARMS:
        require({f.stem for f in (root/arm).glob('*.json')} == set(VERSIONS), arm)
        batch, options = [], []
        for name in VERSIONS:
            raw = read(root/arm/(name+'.json'))
            log = raw['boundary']
            require(raw['variant'] == name and abs(log['origin']-raw['origin']) < 1e-6, name)
            with bindings((audit, 'deadlines', deadlines if name == VERSIONS[1] else ordinary_limits)):
                r, _, spans, trials = audit.examine(problem(job), job, arm, raw, cfg if name == VERSIONS[1] else base)
            options.append([t['before'] for t in trials])
            first = next(t for t in spans if t['stage'] == 'polish')
            resume, waited = log['resume']-log['origin'], log['resume']-log['begin']
            require(first['start'] <= log['begin']-log['origin'] <= resume <= first['end']+.00001 and
                    resume+.001 >= cfg['target'] and waited+r['cpu'] <= r['wall']+.03, name)
            batch.append(dict(arm=arm, variant=name, key=job['key'], pid=raw['pid'], lane=r['lane'],
                              start=raw['begin'], end=raw['end'],
                              resume=resume, wait=waited, deadline=first['limit'], first_end=first['end'],
                              first_steps=raw['core']['candidates'][0]['counts'].get('evaluated', 0),
                              stage=trials[0]['stages'], cost=r['cost'], wall=r['wall'],
                              **{k: r[k] for k in load.FIELDS},
                              cutoff=r['cutoff'], late=r['late'], protected=r['protected'],
                              full_match=int(r['final_id'] == reference['final_id']),
                              same_steps=int(r['iterations'] == int(reference['iterations']))))
        require(options[0] == options[1] and len({t['pid'] for t in batch}) == 2 and
                [r['lane'] for r in batch] == ([0, 1] if arm == 'forward' else [1, 0]) and
                abs(batch[0]['start']-batch[1]['start']) <= cfg['start_tolerance'] and
                max(t['start'] for t in batch) < min(t['end'] for t in batch), arm)
        records.extend(batch)
    good = all(t['full_match'] and t['same_steps'] and t['protected'] and not t['late'] and not t['cutoff']
               for t in records if t['variant'] == VERSIONS[1])
    summary = dict(target=cfg['target'], passed=good, paired_runs=len(records))
    seal(root, {'runs.csv': csv(records), 'summary.json': json_bytes(summary)}, ('v14_boundary', *MODULES), check)
    print(summary)
    for t in records:
        print(t['arm'], t['variant'], t['resume'], t['first_end'], t['cost'], t['cutoff'])


def decision(panel, pressure, late):
    with check_final():
        result = report.decision(panel, pressure)
    files = read(late/'evidence/files.json')
    require(settings() == read(late/'plan.json') and sha(late/'plan.json') == files['plan.json'] and
            sha(late/'audit/summary.json') == files['audit/summary.json'], late)
    for name, code in read(late/'evidence/modules.json').items():
        require(source(name) == code, name)
    raw = report.verified(late, 'runs.csv')
    base = {(t['arm'], t['key']): t for t in report.verified(panel, 'runs.csv')}
    require(len(raw) == 4 and {(t['arm'], t['variant']) for t in raw} ==
            {(a, name) for a in protocol.ARMS for name in VERSIONS}, late)
    comparable = all(row[k] == base[row['arm'], row['key']][k] for row in raw
                     if row['variant'] == VERSIONS[1] for k in load.FIELDS)
    result['checks']['late_resumption'] = read(late/'audit/summary.json')['passed'] and comparable
    result['passed'] = all(result['checks'].values())
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('panel', 'pressure', 'boundary', 'decision'))
    parser.add_argument('paths', type=Path, nargs='+')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if args.mode == 'decision':
        print(json.dumps(decision(*args.paths), indent=2))
    else:
        root, = args.paths
        if args.mode == 'boundary':
            if not args.check:
                experiment(root)
            replay_boundary(root, args.check)
        else:
            with check_final():
                if args.mode == 'panel':
                    tables, stats = audit.replay(root)
                    seal(root, tables, MODULES, args.check)
                    print(stats['gates'], stats['panel_checks'])
                else:
                    if not args.check:
                        load.experiment(root)
                    load.replay(root, args.check)
