"""Validate the new paid freight solves and isolate their effect with V10 fixed."""
import argparse
from collections import Counter
from math import ceil, inf
from pathlib import Path
from statistics import mean

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_fair, audit_retained, run_stable_freight as run
from .audit_gap import csv, excess, outcome, output_files
from .audit_routes import measure
from .common import EPS
from .fair_panel import ARMS, key
from .gap_panel import caps, problem, read, require, route, sha, source
from .stable_seed import identity, signature


def check_selection(rec, j, q, cfg, arm):
    """Rebuild the selected map from all trial prices and the deterministic stage sequence."""
    r, work = rec['result'], rec['work']
    info = r['info']
    k = (j['key'], arm)
    items, ranks = rec['candidates'], rec['ranks']
    require(rec['arm'] == arm and not rec['cutoff'] and r['solver_module'] == run.freight.__name__
            and r['solver'] == info['method'] == 'stable_freight' and info['dispatch'] == work
            and 0 < rec['search_seconds'] < cfg['freight_seconds']-cfg['reserve']
            and rec['search_seconds'] <= info['runtime'] <= rec['wall'] <= cfg['freight_seconds']
            and info['iterations'] == work['evaluated'] + work['alns_tried'] <= cfg['freight_iterations']
            and info['evaluations'] == work['evaluated'] == sum(work.get(t, 0) for t in
                                                            ('projections', 'decodes', 'screened'))
            and all(type(n) is int and n >= 0 for n in work.values())
            and work['alns_tried'] == len(ranks)*cfg['steps'] and work['maps'] == len(items), k)
    require(0 < len(items) <= 15 and len({signature(v['assignment']) for v in items}) == len(items)
            and len(set(ranks)) == len(ranks) == min(cfg['finalists'], sum(v['initial'] is not None for v in items))
            and all(0 <= i < len(items) for i in ranks), k)
    customers = {o.customer for o in q.orders}
    best, selected = inf, None
    accepted = []

    def offer(index, price, stage):
        nonlocal best, selected
        require(0 < price < inf, k)
        if price < best-EPS:
            best, selected = price, index
            accepted.append((stage, price))

    for i, item in enumerate(items):
        home = item['assignment']
        require(set(home) == customers and set(home.values()) <= set(q.satellites)
                and item['source'] in ('distance', 'daily') and ('final_id' in item) == (i in ranks), k)
        if item['initial'] is not None:
            offer(i, item['initial'], 'construct')
    for i in ranks:
        last = items[i]['initial']
        for stage in ('queue', 'alns', 'vans'):
            cost = items[i][stage]
            require(cost <= last + EPS, k)
            offer(i, cost, stage)
            last = cost
    hist = info['incumbent_history']
    require(selected == rec['selected'] and selected in ranks and items[selected]['assignment'] == r['assignment']
            and rec['final_id'] == items[selected]['final_id'] == identity(r, q)
            and abs(best-info['objective']) < EPS and abs(best-info['transport_cost']) < EPS
            and len(hist) == len(accepted), k)
    before = 0.
    for m, (stage, price) in zip(hist, accepted):
        require(m['stage'] == stage and abs(m['objective']-price) < EPS and abs(m['transport_cost']-price) < EPS
                and before <= m['seconds'] <= rec['search_seconds'], k)
        before = m['seconds']
    return signature([items, ranks, selected, work, rec['final_id']])


def historic(root, index, path):
    require(sha(path) == index[path.relative_to(root).as_posix()], path)
    return read(path)


def audit_first(root, cfg, original):
    codes = read(root/'paid.json')
    require(codes == run.payments(root, cfg), 'Unverified first-stage codes')
    paid, inputs, index = audit_fair.freight(root, cfg, codes)
    for j, row in zip(cfg['first'], inputs):
        name = key(j)
        q = problem(j).with_options(free_assignment=True, pool_max=j['boxes'], objective='transport')
        for a in ARMS:
            ref = historic(run.PRIMARY, original, caps.first_path(run.PRIMARY/a, j))
            rec = paid[a, name]
            score = check_selection(rec, j, q, cfg, a)
            old, new = ref['result'], rec['result']
            home = new['assignment']
            row.update({a+'_'+k: value for k, value in dict(
                search_id=score, maps=len(rec['candidates']), selected=rec['selected'],
                old_route=identity(old, q), old_cost=old['info']['objective'],
                old_iterations=old['info']['iterations'], old_supply=old['info']['supply_evaluations'],
                old_assignment=signature(old['assignment']), old_wall=ref['wall'],
                freight_gain=old['info']['objective']-new['info']['objective'],
                remapped=sum(home[c] != s for c, s in old['assignment'].items())).items()})
        for tag in ('search_id', 'old_assignment', 'old_route'):
            row['same_'+tag] = int(row['forward_'+tag] == row['reverse_'+tag])
    return paid, codes, inputs, audit_fair.check_waves(root, cfg, 'freight', index)


def comparison(j, a, fixed, joint, prev, rec, first):
    """Locate the paid assignment among V10's internally generated choices."""
    home = fixed['assignment']
    selected = first['result']['assignment']
    d = excess(j, fixed, joint)
    x, y = joint['objective'], fixed['objective']
    old = float(prev[a+'_sequential'])
    require(abs(x-float(prev[a+'_joint'])) < EPS and abs(x-y-float(prev[a+'_gap'])-(old-y)) < EPS, j['key'])
    match = next((t for t in rec['candidates'] if t['seed']['assignment'] == selected), None)
    return dict(key=j['key'], arm=a, case=j['case'], scenario=j['scenario'], pct=j['labels'][0],
                cap=j['cap'], seven=int(prev['seven']), old_changed=1-int(prev['sequential_same_final']),
                old_work_changed=1-int(prev['sequential_same_schedule_work']),
                old_map_changed=int(bool(int(prev['first_changed']))), old_sequential=old, sequential=y,
                sequential_gain=old-y, joint=x, gap=x-y, result=outcome(x-y), old_result=prev[a+'_result'],
                locked_assignment=home, joint_assignment=joint['assignment'],
                retained=match['slot'] if match else 0,
                ranked=int(any(t['assignment'] == selected for t in rec['prefix']['ranked'])),
                first_price=first['result']['info']['objective'], first_seconds=first['wall'],
                sequential_wall=fixed['wall'], joint_wall=rec['wall'], **d)


def summaries(data):
    for a in ARMS:
        for group in ('all', 'strict', 'mixed', 100, 80, 60, 50, 'old_changed', 'seven', 'old_work_changed'):
            block = [t for t in data if t['arm'] == a and
                     (group in ('all', t['pct'], t['scenario']) or t.get(group) == 1)]
            if not block:
                continue
            n = Counter(r['result'] for r in block)
            x, y, z = (sum(r[field] for r in block) for field in ('joint', 'sequential', 'old_sequential'))
            yield dict(arm=a, group=group, n=len(block), win=n['win'], tie=n['tie'], loss=n['loss'],
                       joint=x, sequential=y, old_sequential=z, sequential_gain=z-y, saving=y-x,
                       percent=100*(y-x)/y, loss_amount=sum(max(t['gap'], 0.) for t in block))


def control_change(j, row, fixed, old, first):
    """New minus prior sequential cost. Separate the first-stage bill from the four final bills."""
    a = row['arm']
    before = {k: float(old[k]) if k != 'assignment' else old[k] for k in
              ('objective', 'pool', 'transport', 'packaging', 'e1_km', 'e2_km', 'assignment',
               'd_stops', 'p_stops', 'trucks', 'vans', 'used_sites', 'radial', 'paired', 'single_vans')}
    diff = excess(j, before, fixed)
    require(abs(before['objective']-row['old_sequential']) < EPS
            and abs(row['sequential_gain']+diff['objective_delta']) < EPS
            and diff['changed_orders'] == first[a+'_remapped'], j['key'])
    return dict(key=row['key'], arm=a, scenario=j['scenario'], pct=row['pct'],
                freight_gain=first[a+'_freight_gain'], prior=before['objective'], current=fixed['objective'],
                result=outcome(diff['objective_delta']), **diff)


def sensitivity(pairs):
    """An ex-post lower-cost reference, never an input to either solver or a timed policy."""
    for row in pairs:
        choices = {k: row[k] for k in ('forward_old_cost', 'reverse_old_cost', 'forward_cost', 'reverse_cost')}
        low = min(choices.values())
        joint = max(row['forward_joint'], row['reverse_joint'])
        yield dict(key=row['key'], scenario=row['scenario'], pct=row['pct'], **choices,
                   cheapest=low, joint=joint, saving=low-joint, result=outcome(joint-low))


def timings(values):
    return dict(n=len(values), mean=mean(values), p95=sorted(values)[ceil(len(values)*.95)-1], maximum=max(values))


def table(data, example):
    return csv(data) if data else csv([example]).splitlines(keepends=True)[0]


def verify(root):
    cfg = run.plan()
    require(read(root/'plan.json') == cfg and len(list(root.glob('*/transport/*.json'))) == 140
            and len(list(root.glob('*/routes/*.json'))) == 560, 'Unexpected panel or run count')
    original, archive = run.reference(run.PRIMARY), run.reference(run.JOINT)
    paid, codes, inputs, admission = audit_first(root, cfg, original)
    initial = {t['input']: t for t in inputs}
    old_locked = {(t['key'], t['arm']): t for t in rows(run.PRIMARY/'audit/runs.csv') if t['policy'] == 'sequential'}
    previous = {r['key']: r for r in rows(run.JOINT/'audit/pairs.csv')}
    jobs = {key(j)+'_'+str(j['cap']): j for j in read(run.JOINT/'plan.json')['tasks'] if j['policy'] == 'joint'}
    pairs, data, runs, events, changes, index = [], [], [], [], [], {}
    for sj in cfg['tasks']:
        k = key(sj)
        j = jobs[k+'_'+str(sj['cap'])]
        require(dict(sj, policy='joint', key=sj['key'].removesuffix('sequential')+'joint') == j, sj['key'])
        old = previous[j['key']]
        p = problem(j)
        q = p.with_options(free_assignment=True, pool_max=j['cap'])
        pair = dict(key=j['key'], scenario=j['scenario'], case=j['case'], cap=j['cap'], pct=j['labels'][0],
                    old_changed=1-int(old['sequential_same_final']), old_work_changed=1-int(old['sequential_same_schedule_work']),
                    old_map_changed=int(bool(int(old['first_changed']))), old_cost_changed=1-int(old['sequential_same_cost']),
                    old_gap_shift=float(old['forward_gap'])-float(old['reverse_gap']))
        for a in ARMS:
            path = route(root, a, sj)
            rec = read(path)
            fixed, trucks = audit_fair.check_record(rec, sj, a, p, paid[a, k], codes[a][k])
            require(abs(measure(q, rec['result'], j, True)['objective']-fixed['objective']) < EPS, j['key'])
            index[a, sj['key']] = dict(wall=fixed['schedule_seconds'], cpu=rec['cpu'],
                                       cutoff=rec['cutoff'], sha256=sha(path))
            joint = historic(run.JOINT, archive, route(run.JOINT, a, j))
            ref = measure(q, joint['result'], j)
            require(joint['arm'] == a and joint['job'] == j and not joint['cutoff']
                    and joint['wall'] <= j['seconds'] and joint['final_id'] == identity(joint['result'], q), j['key'])
            row = comparison(j, a, fixed, ref, old, joint, paid[a, k])
            changes.append(control_change(sj, row, fixed, old_locked[sj['key'], a], initial[k]))
            runs.append(fixed)
            events.extend(trucks)
            data.append(row)
            pair.update({a+'_'+field: value for field, value in dict(
                cost=fixed['objective'], final=fixed['final_id'], prefix=fixed['prefix_id'],
                assignment=signature(fixed['assignment']), work=audit_retained.fingerprints(rec)[1],
                result=row['result'], gap=row['gap'], old_cost=row['old_sequential'], wall=fixed['wall'],
                joint=ref['objective'], joint_final=joint['final_id']).items()})
        for field in ('final', 'prefix', 'assignment', 'work', 'result', 'joint_final'):
            pair['same_'+field] = int(pair['forward_'+field] == pair['reverse_'+field])
        pair['same_cost'] = int(abs(pair['forward_cost']-pair['reverse_cost']) < EPS)
        pair['both_loss'] = int(pair['forward_result'] == pair['reverse_result'] == 'loss')
        pair['any_loss'] = int('loss' in (pair['forward_result'], pair['reverse_result']))
        pairs.append(pair)
    admission += audit_fair.check_waves(root, cfg, 'dispatch', index)
    require(len(pairs) == 280 and len(data) == len(runs) == 560 and len(inputs) == 70
            and [r['key'] for r in pairs if r['old_changed']] == cfg['old_changed']
            and [r['key'] for r in pairs if r['old_work_changed']] == cfg['old_work'], 'Pairing')
    first_fields = ('same_search_id', 'same_route', 'same_iterations', 'same_cost', 'same_old_assignment', 'same_old_route')
    same = [k for k in pairs[0] if k.startswith('same_')]
    stats = dict(freight={k: sum(r[k] for r in inputs) for k in first_fields},
                 pairs={k: sum(r[k] for r in pairs) for k in (*same, 'any_loss', 'both_loss')},
                 first_seconds=timings([r[a+'_seconds'] for r in inputs for a in ARMS]),
                 charged_seconds=timings([r['wall'] for r in runs]),
                 dispatch_seconds=timings([r['schedule_seconds'] for r in runs]),
                 max_evaluations=max(r['evaluations'] for r in runs), max_iterations=max(r['iterations'] for r in runs),
                 cutoff=sum(r['cutoff'] for r in runs), late=sum(r['late'] for r in runs),
                 waves=len(admission), max_load=max(r['peak_load'] for r in admission))
    stats['freight']['same_map'] = sum(not t['changed_orders'] for t in inputs)
    stats['stable'] = (all(stats['freight'][t] == 70 for t in (*first_fields[:4], 'same_map'))
                       and all(stats['pairs'][k] == 280 for k in same) and not stats['late'] and not stats['cutoff'])
    stats['joint_no_losses'] = not stats['pairs']['any_loss']
    stats['first_comparison'] = {}
    for a in ARMS:
        old = sum(r[a+'_old_cost'] for r in inputs)
        new = sum(r[a+'_cost'] for r in inputs)
        stats['first_comparison'][a] = dict(old=old, new=new, saving=old-new, percent=100*(old-new)/old,
                                            remapped=sum(bool(r[a+'_remapped']) for r in inputs),
                                            **Counter(outcome(-r[a+'_freight_gain']) for r in inputs))
    tables = {'freight.csv': csv(inputs), 'runs.csv': csv(runs), 'comparisons.csv': csv(data),
              'pairs.csv': csv(pairs), 'groups.csv': csv(list(summaries(data))), 'control_change.csv': csv(changes),
              'sensitivity.csv': csv(list(sensitivity(pairs))),
              'prior23.csv': csv([r for r in pairs if r['old_changed']]),
              'prior59.csv': csv([r for r in pairs if r['old_work_changed']]),
              'losses.csv': table([r for r in data if r['result']=='loss'], data[0]),
              'admission.csv': csv(admission), 'trucks.csv': csv(events), 'stability.json': json_bytes(stats)}
    return tables, stats


def seal(root, tables, modules, check):
    output_files(root/'audit', tables, check)
    files = {p.relative_to(root).as_posix(): sha(p) for p in sorted(root.rglob('*'))
             if p.suffix in ('.json', '.csv') and 'evidence' not in p.relative_to(root).parts}
    output_files(root/'evidence', {'files.json': json_bytes(files),
                                  'modules.json': json_bytes({n: source(n) for n in modules})}, check)
    print(len(files), 'files checked' if check else 'files indexed', flush=True)


def report(root, check=False):
    tables, stats = verify(root)
    seal(root, tables, (*audit_retained.AUDITORS, 'audit_routes', 'audit_vans', 'audit_repair',
                        'audit_fair', 'audit_retained', 'audit_stable_freight'), check)
    print(stats['freight'], stats['pairs'], 'stable', stats['stable'], flush=True)
    require(stats['stable'], 'Review timing and repeatability before using this control')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    report(args.root, args.check)
