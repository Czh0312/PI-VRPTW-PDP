"""Independent V10 replay, including the predeclared seven, both controls and both ranks."""
import argparse
from collections import Counter
from math import inf
from pathlib import Path
from statistics import mean

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_fair, audit_repair, audit_vans, retained_search, run_retained
from .audit_gap import AUDITORS, csv, excess, ledger, outcome, output_files
from .audit_routes import measure
from .common import EPS
from .fair_panel import ARMS, key
from .gap_panel import caps, problem, read, require, route, sha, source
from .run_retained import PREVIOUS
from .stable_seed import identity, signature

LIMIT = 100000
TERMS = (*audit_repair.TERMS, 'supply_checks')


def work(counts, label, allowed=TERMS):
    used = counts['evaluated']
    require(all(type(n) is int and n >= 0 for n in counts.values())
            and used == sum(counts.get(k, 0) for k in allowed) <= LIMIT
            and not any(counts.get(k) for k in TERMS if k not in allowed), label)
    return used


def replay_moves(changes, t, price, end, label):
    for move in changes:
        require(t <= move['seconds'] <= end and move['objective'] < price - EPS, label)
        t, price = move['seconds'], move['objective']
    return price


def milestones(rec, j, q, seed, elapsed, before, locked):
    """Check cumulative time, stage-local work and physically distinct checkpoints."""
    names = audit_fair.STAGES if locked else audit_repair.STAGES
    k = j['key']
    allowed = audit_repair.TERMS[:-1] if locked else audit_repair.TERMS
    used = work(rec['counts'], k, allowed)
    moves = rec['history'] if locked else rec['changes']
    stages = rec['stages']
    home = seed['assignment']
    start = seed['info']['objective']
    end = rec['elapsed']
    require(tuple(t['stage'] for t in stages) == names and elapsed <= end and
            abs(replay_moves(moves, elapsed, start, end, k) - rec['objective']) < EPS, k)
    last, n = start, 0
    for step in stages:
        name, snap = step['stage'], step['snapshot']
        reached = [m['objective'] for m in moves if m['seconds'] <= step['elapsed']]
        price = step['objective']
        require(elapsed <= step['elapsed'] <= end and n <= step['evaluated'] <= used
                and abs(price - (reached[-1] if reached else start)) < EPS
                and (snap is not None) == (price < last - EPS and name != names[-1]), k)
        if snap is not None:
            require(abs(measure(q, snap, j, True)['objective'] - price) < EPS
                    and (not locked and name != 'rebuild' or snap['assignment'] == home), k)
        if step['elapsed'] >= j['seconds'] - retained_search.MARGIN or before + step['evaluated'] >= LIMIT:
            require(step['cutoff'], k)
        elapsed, last, n = step['elapsed'], price, step['evaluated']
    result = rec['result']
    value = measure(q, result, j, True)
    require(n == used and before + used <= LIMIT and
            abs(value['objective'] - last) < EPS and abs(last - rec['objective']) < EPS
            and (moves or identity(seed, q) == identity(result, q))
            and (not any(s['cutoff'] for s in stages) or rec['cutoff']), k)
    if locked:
        require(result['assignment'] == home and
                not any(m['stage'] in ('cross', 'partners') for m in moves), k)
    return value


def expected_seeds(ranked, q, k):
    """Reconstruct order from logged costs without calling the optimizer's selector."""
    rows = []
    for stream, cap in [('template', 5), ('supply', 4)]:
        group = [r for r in ranked if r['source'] == stream]
        require(len(group) <= cap and [r['rank'] for r in group] == list(range(1, len(group)+1))
                and [r['projected'] for r in group] == sorted(r['projected'] for r in group), k)
        for r in group:
            require(0 < r['cost'] <= r['initial'] + EPS and r['projected'] <= r['initial'] + EPS
                    and set(r['assignment']) == {o.customer for o in q.orders}
                    and set(r['assignment'].values()) <= set(q.satellites), k)
        rows.extend(sorted(group, key=lambda r: r['cost']))
    require(len(rows) == len(ranked), k)
    unique = {}
    for r in rows:
        unique.setdefault(tuple(r['assignment'][o.customer] for o in q.orders), r)
    return list(unique.values())[:2]


def check_joint(rec, j, arm, p, archived):
    """Recompute V10, its V9 incumbent, both seeds and both locked completions."""
    k = j['key']
    q = p.with_options(free_assignment=True, pool_max=j['cap'])
    pre, v9, trials = rec['prefix'], rec['v9'], rec['candidates']
    result = rec['result']
    info = result['info']
    require(rec['job'] == j and rec['arm'] == arm and j['policy'] == 'joint'
            and rec['first_sha256'] is None and rec['first_seconds'] == 0
            and result['solver_module'] == 'experiments.joint_assignment.retained_search'
            and result['solver'] == info['method'] == 'retained_v10'
            and info['free_assignment'] and info['partial_collection'] and info['seed'] == j['seed']
            and info['pool_max'] == j['cap'] and info['objective_mode'] == 'total_cost'
            and 0 < rec['cpu'] <= rec['wall']+.01, k)
    base = pre['result']
    first = measure(q, base, j, True)
    history = list(pre['history'])
    elapsed = pre['elapsed']
    total = Counter(pre['counts'])
    initial = work(total, k, TERMS[:4]+('supply_checks',))
    require(history and abs(replay_moves(history, 0, inf, elapsed, k)-first['objective']) < EPS
            and abs(first['objective']-base['info']['objective']) < EPS and initial == base['info']['iterations']
            and (elapsed < j['seconds']-retained_search.MARGIN or pre['cutoff'])
            and (not pre['cutoff'] or v9['cutoff']), k)
    incumbent = milestones(v9, j, q, base, elapsed, initial, False)
    total.update(v9['counts'])
    history.extend(v9['changes'])
    elapsed = v9['elapsed']
    price = incumbent['objective']
    token = v9_id = identity(v9['result'], q)
    seed_id = identity(base, q)
    same = (v9_id == archived['final_id'] and seed_id == archived['prefix_id']
            and abs(price-float(archived['objective'])) < EPS and total['evaluated'] == int(archived['evaluations']))
    seeds = expected_seeds(pre['ranked'], q, k)
    require(len(trials) <= len(seeds) and (rec['cutoff'] or len(trials) == len(seeds))
            and not (v9['cutoff'] and trials), k)
    chosen, detail = 0, []
    first_cost = price
    for i, (trial, ranked) in enumerate(zip(trials, seeds), 1):
        seed = trial['seed']
        home = seed['assignment']
        fixed = q.assigned(home)
        cost = measure(fixed, seed, j, True)['objective']
        require(trial['slot'] == i and trial['source'] == ranked['source'] and trial['rank'] == ranked['rank']
                and home == ranked['assignment'] and identity(seed, fixed) == ranked['token']
                and abs(cost-ranked['cost']) < EPS and abs(cost-seed['info']['objective']) < EPS
                and (not trial['cutoff'] or i == len(trials)), k)
        val = milestones(trial, j, fixed, seed, elapsed, total['evaluated'], True)
        total.update(trial['counts'])
        obj = val['objective']
        stop = trial['elapsed']
        require(stop < j['seconds']-retained_search.MARGIN or trial['cutoff'], k)
        candidate_id = identity(trial['result'], fixed)
        gain = price-obj
        if gain > EPS:
            price, token, chosen = obj, candidate_id, i
            history.append(dict(stage='fixed'+str(i), objective=trial['objective'], seconds=stop,
                                pool=val['pool'], transport_cost=val['transport']))
        if i == 1:
            first_cost = price
        detail.append(dict(key=k, arm=arm, slot=i, source=trial['source'], projected_rank=trial['rank'],
                           estimated=ranked['projected'], initial=ranked['initial'], seed=cost, cost=obj,
                           pool=val['pool'], repair_gain=cost-obj, additional_gain=gain if gain > EPS else 0.,
                           seed_id=ranked['token'], final_id=candidate_id, seconds=stop-elapsed,
                           evaluations=trial['counts']['evaluated'], cutoff=int(trial['cutoff']),
                           changed_vs_v9=sum(s != v9['result']['assignment'][c] for c,s in home.items())))
        elapsed = stop
    cutoff = v9['cutoff'] or len(trials) != len(seeds) or any(t['cutoff'] for t in trials)
    require(cutoff == rec['cutoff'] and elapsed <= info['runtime'] <= rec['wall']
            and info['incumbent_history'] == history and total == rec['counts'] == info['dispatch']
            and info['iterations'] == info['evaluations'] == work(rec['counts'], k)
            and chosen == rec['selected'] and token == rec['final_id'] == identity(result, q), k)
    final = measure(q, result, j)
    require(abs(final['objective']-price) < EPS and abs(info['objective']-price) < EPS
            and price <= incumbent['objective']+EPS, k)
    row = dict(key=k, arm=arm, policy='joint', case=j['case'], scenario=j['scenario'], cap=j['cap'],
               pct=j['labels'][0], first_seconds=0., schedule_seconds=rec['wall'], wall=rec['wall'],
               cpu=rec['cpu'], cutoff=int(rec['cutoff']), late=int(rec['wall'] > j['seconds']),
               iterations=info['iterations'], evaluations=info['evaluations'], prefix_id=seed_id,
               prefix=first['objective'], v9=incumbent['objective'], v9_id=v9_id, v9_match=int(same),
               v9_seconds=v9['elapsed'], v9_work=initial+v9['counts']['evaluated'],
               candidates=len(trials), selected=chosen, after_first=first_cost, final_id=token, **final)
    return row, detail, ledger(arm, j, result), incumbent


def fingerprints(rec):
    """Separate repeatability of the candidate pool and of the actual work from clock jitter."""
    def stage(record):
        return (record['counts'], [(s['stage'], s['evaluated'], s['objective'], s['snapshot'])
                                   for s in record['stages']])
    if rec['job']['policy'] == 'sequential':
        return None, signature([rec['prefix']['counts'], stage(rec)])
    candidates = [(x['source'], x['rank'], x['seed'], x['result']) for x in rec['candidates']]
    return (signature([rec['prefix']['ranked'], candidates]),
            signature([rec['prefix']['counts'], stage(rec['v9']), *map(stage, rec['candidates'])]))


def compare(j, arm, tags, joint, locked, incumbent, past, pilot, records):
    """Positive gap is a loss. Never credit a change in the freight decision to V10."""
    gap = excess(j, locked, joint)
    change = excess(j, incumbent, joint)
    joint_rec, fixed_rec = records
    x, y = joint['objective'], locked['objective']
    v9, original = float(past['joint']), float(past['sequential'])
    same_control = x-original
    gain = v9-x
    require(abs((x-y)-(float(past['gap'])-gain+(original-y))) < EPS, j['key'])
    info = dict(tags, arm=arm, joint=x, sequential=y, gap=x-y, result=outcome(x-y),
                v9=v9, v9_sequential=original, v9_gap=float(past['gap']), v9_result=past['result'],
                v9_with_fresh=outcome(v9-y), control_change=y-original, gain=gain,
                vs_v9=outcome(-gain), fixed_gap=same_control, fixed_result=outcome(same_control),
                first_cost=joint['after_first'], first_gain=joint['v9']-joint['after_first'],
                second_gain=joint['after_first']-x, selected=joint['selected'], candidates=joint['candidates'],
                first_vs_fresh=outcome(joint['after_first']-y), first_vs_fixed=outcome(joint['after_first']-original),
                v9_match=joint['v9_match'], v9_seconds=joint['v9_seconds'], v9_work=joint['v9_work'],
                extra_work=joint['evaluations']-joint['v9_work'], extra_seconds=joint['wall']-joint['v9_seconds'],
                trial_match=None, v9_wall=float(past['joint_wall']),
                joint_wall=joint['wall'], fixed_wall=locked['wall'], paid_wall=locked['first_seconds'],
                cutoff=joint['cutoff']+locked['cutoff'], late=joint['late']+locked['late'],
                joint_pool=joint['pool'], locked_pool=locked['pool'], joint_trucks=joint['trucks'],
                locked_trucks=locked['trucks'], joint_vans=joint['vans'], locked_vans=locked['vans'],
                changed_partners=audit_vans.changes(joint_rec['v9']['result'], joint_rec['result']),
                different_partners=audit_vans.changes(fixed_rec['result'], joint_rec['result']),
                **{'vs_incumbent_'+f: change[f] for f in
                   ('e1', 'e2', 'pool_cost', 'pool_delta', 'trucks_delta', 'vans_delta', 'changed_orders')}, **gap)
    if pilot:
        info.update(trial_match=int(joint['final_id'] == pilot['final_id']),
                    trial_wall=float(pilot['wall']), trial_evaluations=int(pilot['evaluations']))
    return info


def pair(tags, detail, records):
    group = dict(tags)
    for policy, (left, right) in zip(('joint', 'sequential'), zip(*records)):
        x, y = left['result']['info'], right['result']['info']
        a, b = fingerprints(left), fingerprints(right)
        if policy == 'joint':
            group['joint_same_candidates'] = int(a[0] == b[0])
            group['joint_same_selected'] = int(left['selected'] == right['selected'])
        group[policy+'_same_final'] = int(left['final_id'] == right['final_id'])
        group[policy+'_same_cost'] = int(abs(x['objective']-y['objective']) < EPS)
        group[policy+'_same_schedule_work'] = int(a[1] == b[1])
    for row in detail:
        for name in ('v9', 'v9_sequential', 'v9_gap', 'joint', 'sequential', 'gap', 'result', 'gain',
                     'fixed_gap', 'fixed_result', 'selected', 'candidates', 'joint_wall', 'fixed_wall'):
            group[row['arm']+'_'+name] = row[name]
    losses = sum(d['result'] == 'loss' for d in detail)
    group.update(loss_rounds=losses, both_loss=int(losses == 2), any_loss=int(losses > 0),
                 same_result=int(detail[0]['result'] == detail[1]['result']),
                 cutoff=sum(d['cutoff'] for d in detail), late=sum(d['late'] for d in detail))
    return group


def summarize(data):
    for a in ARMS:
        block = [r for r in data if r['arm'] == a]
        for tag in ('all', 'strict', 'mixed', 100, 80, 60, 50, 'seven', 'other', 'focus', 'prior',
                    'six', 'affected', 'stable_freight_map', 'unstable_freight_map', 'same', 'changed'):
            def include(r):
                if tag in ('seven', 'focus', 'prior', 'six', 'affected'):
                    return r[tag]
                if tag == 'other':
                    return not r['seven']
                if tag in ('same', 'changed'):
                    return bool(r['changed_orders']) == (tag == 'changed')
                if tag in ('stable_freight_map', 'unstable_freight_map'):
                    return bool(r['first_changed']) == (tag == 'unstable_freight_map')
                return tag in ('all', r['scenario'], r['pct'])
            part = [r for r in block if include(r)]
            if not part:
                continue
            totals = {k: sum(r[k] for r in part) for k in
                      ('joint', 'sequential', 'v9', 'v9_sequential', 'gain', 'control_change',
                       'first_gain', 'second_gain', 'e1', 'e2', 'pool_cost', 'cutoff', 'late')}
            for field, prefix in [('result', ''), ('fixed_result', 'fixed_'), ('vs_v9', 'vs_v9_'),
                                  ('v9_with_fresh', 'v9_fresh_'), ('v9_result', 'previous_')]:
                counts = Counter(t[field] for t in part)
                for k in ('win', 'tie', 'loss'):
                    totals[prefix+k] = counts[k]
            x, y, old = (totals[k] for k in ('joint', 'sequential', 'v9_sequential'))
            yield dict(arm=a, group=tag, n=len(part), saving=y-x, percent=100*(y-x)/y,
                       fixed_saving=old-x, fixed_percent=100*(old-x)/old, **totals)


def contributions(data):
    """Hold the new locked runs constant and add one dispatch candidate at a time."""
    for arm in ARMS:
        for tag in ('all', 'seven', 'other'):
            part = [r for r in data if r['arm'] == arm and (tag == 'all' or bool(r['seven']) == (tag == 'seven'))]
            if not part:
                continue
            previous = [r['v9'] for r in part]
            baseline = sum(r['sequential'] for r in part)
            for name in ('v9', 'first_cost', 'joint'):
                costs = [r[name] for r in part]
                gains = [a-b for a, b in zip(previous, costs)]
                verdicts = Counter(outcome(r[name]-r['sequential']) for r in part)
                yield dict(arm=arm, group=tag, stage=name, n=len(part), total=sum(costs),
                           improved=sum(d > EPS for d in gains), worse=sum(d < -EPS for d in gains),
                           gain=sum(gains), win=verdicts['win'], tie=verdicts['tie'], loss=verdicts['loss'],
                           percent=100*(baseline-sum(costs))/baseline)
                previous = costs


def pilot_match(j, arm, record, index, p):
    """Compare both alternatives to the archived single-process pilot only after solving."""
    path = route(PREVIOUS/'shortlist', arm, j)
    old = audit_vans.historic(PREVIOUS, index, path)
    require(old['job'] == j and old['arm'] == arm and len(old['candidates']) == 2, path)
    return len(record['candidates']) == 2 and all(
        t['source'] == 'template' and t['rank'] == ref['rank']
        and abs(ref['initial']-t['seed']['info']['objective']) < EPS
        and identity(t['result'], p) == identity(ref['result'], p)
        and t['counts']['evaluated'] == ref['work']
        for t, ref in zip(record['candidates'], old['candidates']))


def verify(root, retest=None):
    from .probe_fair import routes_changed
    cfg, dispatch = run_retained.settings(root)
    require(read(root/'dispatch.json') == dispatch, 'V10 dispatch drift')
    joint_root = retest or root
    codes = read(root/'paid.json')
    paid, inputs, first = audit_fair.freight(root, cfg, codes)
    transport = {r['input']: r for r in inputs}
    old_codes = read(PREVIOUS/'paid.json')
    for j in cfg['first']:
        for a in ARMS:
            path = caps.first_path(PREVIOUS/a, j)
            require(sha(path) == old_codes[a][key(j)], path)
            old_map = read(path)['result']['assignment']
            new_map = paid[a, key(j)]['result']['assignment']
            transport[key(j)][a+'_changed_from_v9'] = sum(new_map[c] != s for c, s in old_map.items())
    historical = {t: {(r['key'], r['arm']): r for r in rows(PREVIOUS/('audit/'+t+'.csv'))}
                  for t in ('comparisons', 'runs', 'shortlist')}
    records_index = {}
    pilot_index = read(PREVIOUS/'evidence/files.json')
    runs, data, pairs, candidates, events, vans = [], [], [], [], [], []
    for sj, j in zip(cfg['tasks'][::2], cfg['tasks'][1::2]):
        k = j['key']
        p = problem(j)
        require(key(sj) == key(j) and sj['cap'] == j['cap'] and j['boxes'] == p.total, k)
        tags = dict(key=k, scenario=j['scenario'], case=j['case'], cap=j['cap'], pct=j['labels'][0],
                    seven=int(k in dispatch['targets']), first_changed=transport[key(j)]['changed_orders'],
                    **{n: int(k in cfg[n]) for n in ('focus', 'prior', 'six', 'affected')})
        detail, records = [], []
        for a in ARMS:
            joint, locked = read(route(joint_root, a, j)), read(route(root, a, sj))
            archive = historical['runs'][k, a]
            free, trials, trucks, incumbent = check_joint(joint, j, a, p, archive)
            fixed, loads = audit_fair.check_record(locked, sj, a, p, paid[a, key(j)], codes[a][key(j)])
            # Each control must also be feasible under the joint search's options.
            q = p.with_options(free_assignment=True, pool_max=j['cap'])
            require(abs(measure(q, locked['result'], j, True)['objective']-fixed['objective']) < EPS, k)
            old = historical['comparisons'][k, a]
            pilot = historical['shortlist'].get((k, a))
            require(bool(pilot) == bool(tags['seven']) and abs(float(old['joint'])-float(archive['objective'])) < EPS, k)
            records.append((joint, locked))
            comparison = compare(j, a, tags, free, fixed, incumbent, old, pilot, records[-1])
            comparison['changed_from_v9_freight'] = transport[key(j)][a+'_changed_from_v9']
            if pilot:
                comparison['pilot_both_candidates'] = int(pilot_match(j, a, joint, pilot_index, q))
            if free['selected']:
                for van in routes_changed(j, a, joint['result'], joint['v9']['result']):
                    van['policy'] = 'v10' if van['policy'] == 'joint' else 'v9'
                    vans.append(van)
            detail.append(comparison)
            for t, row, rec in ((j, free, joint), (sj, fixed, locked)):
                dest = joint_root if t is j else root
                records_index[a, t['key']] = dict(wall=row['schedule_seconds'], cpu=rec['cpu'],
                                                 cutoff=rec['cutoff'], sha256=sha(route(dest, a, t)))
                runs.append(row)
            candidates.extend(trials)
            events.extend(trucks)
            events.extend(loads)
        data.extend(detail)
        pairs.append(pair(tags, detail, records))
    require(len(runs) == len(list(root.glob('*/routes/*.json'))) == 1120
            and len(paid) == len(list(root.glob('*/transport/*.json'))) == 140 and len(pairs) == 280, root)
    auxiliary = {}
    if retest:
        from .audit_guard_retained import check_retest
        waves, repeated = check_retest(root, retest, cfg, records_index, runs)
        auxiliary['retest.csv'] = csv(repeated)
    else:
        waves = (audit_fair.check_waves(root, cfg, 'freight', first)
                 + audit_fair.check_waves(root, cfg, 'dispatch', records_index))
    stats = audit_fair.stability(inputs, pairs, runs, waves)
    stats['v9'] = dict(reproduced=sum(r['v9_match'] for r in data),
                       regressions=sum(r['vs_v9'] == 'loss' for r in data),
                       improved=sum(r['vs_v9'] == 'win' for r in data),
                       average_before=mean(r['v9_wall'] for r in data),
                       average_incumbent=mean(r['v9_seconds'] for r in data),
                       average_extra=mean(r['extra_seconds'] for r in data))
    stats['selection'] = dict(retained=Counter(r['candidates'] for r in data),
                              selected=Counter(r['selected'] for r in data),
                              sources=Counter(r['source'] for r in candidates),
                              pilot_both_candidates=sum(r.get('pilot_both_candidates', 0) for r in data),
                              pilot_reproduced=sum(r['trial_match'] or 0 for r in data))
    stats['complete'] = not (stats['pairs']['late'] or stats['pairs']['cutoff'])
    stats['accepted'] = (stats['complete'] and stats['v9']['reproduced'] == 560
                         and not stats['v9']['regressions'] and not stats['pairs']['any_loss']
                         and not any(r['fixed_result'] == 'loss' for r in data)
                         and all(stats['pairs'][n] == 280 for n in stats['pairs'] if n.startswith('joint_same'))
                         and all(r['candidates'] == 2 for r in data))
    def table(part, example):
        return csv(part) if part else csv([example]).splitlines(keepends=True)[0]
    unstable = {r['key'] for r in pairs if any(not r[k] for k in r if k.startswith('joint_same'))}
    changes = [r for r in pairs if r['key'] in unstable or not r['sequential_same_final']
               or r['first_changed'] or r['cutoff'] or r['late'] or r['any_loss']]
    warnings = [r for r in data if r['key'] in unstable or r['result'] == 'loss' or r['vs_v9'] == 'loss' or
                r['fixed_result'] == 'loss' or r['late'] or r['cutoff'] or r['candidates'] != 2 or not r['v9_match']]
    return {**auxiliary, 'runs.csv': csv(runs), 'comparisons.csv': csv(data), 'pairs.csv': csv(pairs),
            'candidates.csv': csv(candidates), 'trucks.csv': csv(events), 'freight.csv': csv(inputs),
            'van_changes.csv': table(vans, dict(key='', arm='', policy='')),
            'groups.csv': csv(list(summarize(data))), 'contributions.csv': csv(list(contributions(data))),
            'seven.csv': csv([r for r in data if r['seven']]), 'changes.csv': table(changes, pairs[0]),
            'exceptions.csv': table(warnings, data[0]), 'admission.csv': csv(waves),
            'stability.json': json_bytes(stats)}, stats


def report(root, check=False):
    guarded = 'guard' in read(root/'dispatch.json')
    if guarded:
        from .guard_retained import PRIMARY
        tables, stats = verify(PRIMARY, retest=root)
    else:
        tables, stats = verify(root)
    output_files(root/'audit', tables, check)
    files = {p.relative_to(root).as_posix(): sha(p) for p in sorted(root.rglob('*'))
             if p.suffix in ('.json', '.csv') and 'evidence' not in p.relative_to(root).parts}
    modules = {n: source(n) for n in (*AUDITORS, 'audit_routes', 'audit_vans', 'audit_repair',
                                      'audit_fair', 'audit_retained')}
    if guarded:
        modules['audit_guard_retained'] = source('audit_guard_retained')
    output_files(root/'evidence', {'files.json': json_bytes(files), 'modules.json': json_bytes(modules)}, check)
    print(len(files), 'files checked' if check else 'files indexed', stats['pairs'], 'accepted', stats['accepted'], flush=True)
    require(stats['accepted'], 'Review complete audit and exceptions before accepting V10')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    report(args.root, args.check)
