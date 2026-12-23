"""Check the complete V10 timing repeat against the first paired experiment."""
from . import audit_fair, guard_retained as guard, run_cached
from .audit_retained import fingerprints
from .fair_panel import ARMS
from .gap_panel import read, require, route, sha

REFERENCE = '15733faa78f5aeb83cacc083cc3fb960c9dfd6590648ca0df1b542d42e35e154'


def admissions(root, cfg, index, details):
    queues = {a: guard.sequence(cfg, a) for a in ARMS}
    results = []
    slow = resumed = False
    for n, path in enumerate(sorted((root/'dispatch').glob('*.json'))):
        log = read(path)
        rounded = audit_fair.check_admission(log)
        arm = log['arm']
        require(path.name == f'{n:04}.json' and log['slow'] == slow and log['resumed'] == resumed
                and arm == next(a for a in ARMS if queues[a]), path)
        todo = queues[arm]
        block = log['results']
        require(todo[0]['key'] == log['next_key'] and [r['key'] for r in block] ==
                [j['key'] for j in guard.batch(todo, log['slots'])], path)
        require(len(block) <= cfg['workers'] and
                (len(block) <= 1 or all(j['labels'][0] != guard.SERIAL_CAP for j in todo[:len(block)])), path)
        for r in block:
            require(r == dict(key=r['key'], **index[arm, r['key']]) and
                    0 < r['wall'] <= log['elapsed'], path)
        samples = log['readings']
        results.append(dict(stage='retest', wave=n, arm=arm, n=len(block), slots=log['slots'],
                            resumed=int(resumed), attempts=len(samples), roundoff_samples=rounded, slow=int(slow),
                            wait=log['wait'], idle=log['idle'], elapsed=log['elapsed'],
                            load=samples[-1]['load'], busy=samples[-1]['busy'],
                            peak_load=max(s['load'] for s in samples), peak_busy=max(s['busy'] or 0 for s in samples),
                            cutoff=sum(r['cutoff'] for r in block)))
        del todo[:len(block)]
        resumed = not log['slots']
        slow = resumed or (run_cached.slow_after(block, details) if 'cache' in details else guard.slow_after(block))
    require(not resumed and not any(queues.values()) and sum(r['n'] for r in results) == 560, 'Missing jobs')
    return results


def check_retest(primary, root, cfg, index, runs):
    cached = 'cache' in read(root/'dispatch.json')
    base, details = run_cached.settings() if cached else guard.settings()
    require(primary == guard.PRIMARY and cfg == read(root/'plan.json') == base
            and details == read(root/'dispatch.json') and len(list(root.glob('*/routes/*.json'))) == 560,
            'Requalification protocol')
    manifest = primary/'evidence/files.json'
    require(sha(manifest) == REFERENCE, 'Changed first experiment')
    files = read(manifest)
    for name in ('plan.json', 'paid.json', 'dispatch.json', 'audit/stability.json', 'audit/runs.csv'):
        require(sha(primary/name) == files[name], name)
    lookup = {(r['arm'], r['key']): r for r in runs}
    repeated = []
    for job in cfg['tasks']:
        k = job['key']
        if job['policy'] == 'sequential':
            for a in ARMS:
                require(index[a, k]['sha256'] == files[route(primary, a, job).relative_to(primary).as_posix()], k)
            continue
        old = {}
        for a in ARMS:
            path = route(primary, a, job)
            require(sha(path) == files[path.relative_to(primary).as_posix()], path)
            old[a] = read(path)
        for a in ARMS:
            before, after = old[a], lookup[a, k]
            require(before['job'] == job and before['arm'] == a, k)
            full = next((o for o in old.values() if not o['cutoff']), None)
            record = read(route(root, a, job))
            require(('table_seconds' in record) == cached, k)
            if cached:
                setup = record['table_seconds']
                require(0 <= setup <= record['wall'] - record['result']['info']['runtime'], k)
                if not record['cutoff']:
                    require(setup + record['candidates'][-1]['elapsed'] < job['seconds'] - details['margin'], k)
            same_search = full is not None and fingerprints(full) == fingerprints(record)
            if not record['cutoff']:
                require(same_search and record['final_id'] == full['final_id'], k)
            repeated.append(dict(key=k, arm=a, scenario=job['scenario'], pct=job['labels'][0],
                                 original_wall=before['wall'], guarded_wall=after['wall'],
                                 original_cpu=before['cpu'], guarded_cpu=after['cpu'],
                                 original_cutoff=int(before['cutoff']), guarded_cutoff=after['cutoff'],
                                 original_evaluations=before['counts']['evaluated'], evaluations=after['evaluations'],
                                 full_evaluations=full['counts']['evaluated'] if full else None,
                                 same_work=int(full is not None and full['counts'] == record['counts']),
                                 same_search=int(same_search), table_seconds=record.get('table_seconds', 0.),
                                 same_final=int(before['final_id'] == after['final_id']),
                                 original=before['result']['info']['objective'], cost=after['objective']))
    return admissions(root, cfg, index, details), repeated
