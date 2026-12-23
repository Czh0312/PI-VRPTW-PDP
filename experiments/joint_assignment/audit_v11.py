"""Reprice the V11 development panel and separate map choice from schedule improvements."""
import argparse
from collections import Counter
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_panel_acceptance as panel, run_v11 as runner, v11_search as search
from .audit_gap import csv, ledger, outcome
from .audit_routes import measure, van_order
from .audit_stable_freight import seal, table, timings
from .common import BOX, EPS, WASH
from .gap_panel import ARCHIVE, problem, read, require, route, sha
from .stable_seed import TRIALS, identity, signature
from .v11_supply import REFERENCE


def references():
    files = read(REFERENCE/'evidence/files.json')

    def verified(name):
        require(sha(REFERENCE/name) == files[name], name)
        return rows(REFERENCE/name)

    base = {}
    for t in verified('audit/runs.csv'):
        for name in ('cost', 'e1', 'e2', 'pool', 'wall'):
            t[name] = float(t[name])
        t['feasible'] = int(t['feasible'])
        base[t['arm'], t['key']] = t
    focus = {t['key']: t for t in verified('audit/persistent.csv')}
    cuts = {t['key'] for t in verified('audit/flagged.csv') if int(t['cutoff'])}
    require(len(base) == 7560 and len(focus) == 155 and len(cuts) == 7 and
            sum(r['changed_orders'] == '0' for r in focus.values()) == 82, 'Changed panel')
    return base, focus, cuts, files


def batches(root, cfg):
    todo, logs, index = runner.order(cfg), [], {}
    slow = False
    for i, path in enumerate(sorted((root/'dispatch').glob('*.json'))):
        w = read(path)
        width, readings = w['slots'], w['readings']
        require(path.name == f'{i:04}.json' and todo and (w['arm'], w['next_key']) ==
                (todo[0][0], todo[0][1]['key']) and slow == w['slow'], path)
        require(readings and all(r['slots'] == runner.width(r, slow) for r in readings) and
                not any(r['slots'] for r in readings[:-1]) and readings[-1]['slots'] == width and
                w['wait'] == readings[-1]['elapsed'] and (width or w['wait'] >= 60), path)
        tasks = [(arm, j) for arm, j in todo[:width*cfg['chunk']] if arm == w['arm']]
        require([t['key'] for t in w['results']] == [j['key'] for _, j in tasks], path)
        for slot in range(width):
            require(sum(t['wall'] for t in w['results'][slot::width]) <= w['elapsed']+.001, path)
        for t in w['results']:
            index[w['arm'], t['key']] = t
        logs.append(dict(batch=i, arm=w['arm'], slots=width, n=len(tasks), slow=int(slow), wait=w['wait'],
                         elapsed=w['elapsed'], load=readings[-1]['load'], busy=readings[-1]['busy'],
                         peak_load=max([w['load_after']]+[r['load'] for r in readings])))
        slow = runner.slow_after(w['results'])
        del todo[:len(tasks)]
    require(not todo and len(index) == len(list(root.glob('*/routes/*.json'))) == 1960, 'Incomplete dispatch')
    return logs, index


def verify_seed(q, j, branch, fixed=None):
    s, w = branch['seed'], Counter(branch['counts'])
    k = j['key']
    require(all(0 <= x <= y <= n for x, y, n in zip(s['attempts'], s['planned'], TRIALS, strict=True)) and
            w['wave_plans'] == sum(s['attempts']) and 0 <= s['seconds'] <= s['wall'] and
            (s['cutoff'] or (s['attempts'] == s['planned'] and not s['timeout'] and
                             not s.get('recovery_cutoff'))), k)
    require(branch['cutoff'] or (not s['cutoff'] and
                                w['alns_tried'] == w['finalists']*search.stable_search.ALNS_STEPS), k)
    require(w['plans'] == sum(x['generated'] for x in branch['shapes']), k)
    if 'initial' not in s:
        return None
    r = s['initial']
    require(fixed is None or fixed == r['assignment'], k)
    start = measure(q, r, j, True)
    require(abs(start['objective']-s['objective']) < EPS and branch['objective'] <= start['objective']+EPS, k)
    return identity(r, q)


def load_pairs(r):
    return sorted(tuple(sorted(e['order_id'] for e in t['events'] if e['kind'] == 'd'))
                  for t in r['e2_trips'])


def interrupted_stage(rec):
    if not rec['cutoff']:
        return ''
    if rec['prefix']['cutoff']:
        return 'seed' if rec['prefix']['seed']['cutoff'] else 'joint'
    if rec['proposal']['cutoff'] or not rec['locked']:
        return 'proposal'
    if rec['locked']['cutoff']:
        return 'locked_seed' if rec['locked']['seed']['cutoff'] else 'locked'
    return 'polish'


def examine(p, j, a, rec):
    k, r = j['key'], rec['result']
    q = p.with_options(free_assignment=True, pool_max=j['cap'])
    prefix, proposal, locked = (rec[name] for name in ('prefix', 'proposal', 'locked'))
    info = r['info']
    require(rec['job'] == j and rec['arm'] == a and r['solver'] == info['method'] == 'joint_v11'
            and r['solver_module'] == search.__name__ and info['seed'] == j['seed'] == 42
            and info['free_assignment'] and info['partial_collection'] and 0 < rec['cpu'] <= rec['wall']+.01
            and 0 < rec['search_seconds'] <= info['runtime'] <= rec['wall'], k)
    start = verify_seed(q, j, prefix)
    work = Counter(prefix['counts'])+Counter(proposal['counts'])
    paid_map = locked_start = None
    if locked:
        full = p.with_options(free_assignment=True, pool_max=p.total, objective='transport')
        proposal_route = proposal['schedule']
        value = measure(full, proposal_route, dict(j, cap=p.total), True)
        require(abs(value['transport']-proposal['cost']) < EPS, k)
        paid_map = proposal_route['assignment']
        locked_start = verify_seed(q, j, locked, paid_map)
        work.update(locked['counts'])
    sources, slots, seen, details = {}, {}, {}, []
    winner = None
    for t in rec['candidates']:
        name, slot = t['source'], t['slot']
        x, y = t['before'], t['after'] or t['before']
        home = x['assignment']
        v = measure(q, x, j, True)
        u = measure(q, y, j, True) if t['after'] else v
        require(name in ('joint', 'transport', 'runner') and name not in sources
                and x['assignment'] == y['assignment'] == slots.setdefault(slot, home)
                and (name != 'transport' or (home == paid_map and abs(locked['objective']-t['initial']) < EPS))
                and (name != 'joint' or (slot == 1 and abs(prefix['objective']-t['initial']) < EPS))
                and abs(v['objective']-t['initial']) < EPS and abs(u['objective']-t['cost']) < EPS, k)
        prior = t['initial']
        for m in t['changes']:
            require(m['objective'] < prior-EPS and abs(m['objective']-m['transport']-
                    m['pool']*BOX-j['boxes']*WASH) < EPS, k)
            prior = m['objective']
        token = identity(x, q)
        after = identity(y, q)
        require(abs(prior-t['cost']) < EPS and bool(t['changes']) == bool(t['after']) and
                t['reused'] == (token in seen) and (not t['reused'] or (not t['counts'] and seen[token] == after)), k)
        seen[token] = after
        work.update(t['counts'])
        sources[name] = t
        if winner is None or t['cost'] < winner['cost']-EPS:
            winner = t
        details.append(dict(arm=a, key=k, slot=slot, source=name, initial=t['initial'], cost=t['cost'],
                            gain=t['initial']-t['cost'], stages='|'.join(m['stage'] for m in t['changes']),
                            pairs_changed=int(load_pairs(x) != load_pairs(y)), queues_changed=int(van_order(x) != van_order(y)),
                            home=signature(home), before=token, after=after, cached=int(t['reused'])))
    require('joint' in sources and (not locked or not locked['objective'] or 'transport' in sources) and
            len(slots) == len({signature(h) for h in slots.values()}) == rec['slots'] <= 2 and
            set(slots) == set(range(1, len(slots)+1)), k)
    require(work == Counter(info['dispatch']) and search.spent(work) == info['iterations'] and
            work['evaluated'] == info['evaluations'] and
            (rec['cutoff'] or (not prefix['cutoff'] and not proposal['cutoff'] and locked and
                              not locked['cutoff'] and rec['search_seconds'] < j['seconds']-search.MARGIN)), k)
    measured = measure(q, r, j)
    require(ledger(a, j, r) and identity(r, q) == rec['final_id'] ==
            identity(winner['after'] or winner['before'], q) and abs(measured['objective']-winner['cost']) < EPS and
            rec['selected'] == winner['slot'] and rec['source'] == winner['source'], k)
    s = prefix['seed']
    before = min(t['initial'] for t in sources.values())
    first = min(t['cost'] for t in sources.values() if t['slot'] == 1)
    same_home = min(t['initial'] for t in sources.values() if t['slot'] == 1)
    counts = [part['counts'] for part in (prefix, proposal, locked) if part] + [t['counts'] for t in rec['candidates']]
    rollup = dict(arm=a, key=k, case=j['case'], orders=j['orders'], cap=j['cap'], pct=j['labels'][0],
                  scenario=j['scenario'], policy='joint', slots=rec['slots'], selected=rec['selected'],
                  source=rec['source'], feasible=1, initial=int(bool(start)), start_id=start, locked_start=locked_start,
                  seed_cut=int(s['cutoff']), attempts=sum(s['attempts']), planned=sum(s['planned']),
                  locked_seed_cut=int(bool(locked and locked['seed']['cutoff'])),
                  interrupted_stage=interrupted_stage(rec),
                  seed_seconds=s['seconds'], proposal_seconds=proposal['elapsed'], early=work['early_start'],
                  cutoff=int(rec['cutoff']), late=int(rec['wall'] > j['seconds']), wall=rec['wall'], cpu=rec['cpu'],
                  iterations=info['iterations'], work_id=signature([counts, prefix['shapes'], locked and locked['shapes']]),
                  candidates_id=signature([{k: v for k, v in d.items() if k != 'arm'} for d in details]),
                  prefix=prefix['objective'], joint_polished=sources['joint']['cost'], first_initial=same_home,
                  first_polished=first, before_polish=before,
                  map_and_seed_gain=prefix['objective']-before, polish_gain=before-measured['objective'],
                  final_id=rec['final_id'], cost=measured['objective'], assignment=measured['assignment'],
                  e1=measured['e1_km']*j['e1_rate'], e2=measured['e2_km']*j['e2_rate'], pool=measured['pool'])
    return rollup, details


def diagnostics(records):
    """Compare subsets of paid candidates. Never rerun or reallocate unused time."""
    groups = {}
    for r in records:
        labels = ['all']
        if r['focus']:
            labels.extend(['prior_losses', 'same_map' if r['same_map_focus'] else 'different_map'])
        if r['orders'] == 20:
            labels.append('orders20')
            if r['pct'] == 100:
                labels.extend(['full20', 'full20_'+r['scenario']])
        for label in labels:
            groups.setdefault((r['arm'], label), []).append(r)
    for (arm, label), group in groups.items():
        for stage in ('previous', 'prefix', 'joint_polished', 'first_initial', 'first_polished', 'before_polish', 'cost'):
            results = Counter(outcome(t[stage]-t['control']) for t in group)
            yield dict(arm=arm, scope=label, stage=stage, n=len(group), win=results['win'], tie=results['tie'],
                       loss=results['loss'], cost=sum(t[stage] for t in group),
                       saving=sum(t['control']-t[stage] for t in group),
                       to_final=sum(t[stage]-t['cost'] for t in group),
                       improved=sum(t[stage] > t['cost']+EPS for t in group))


def replay(root):
    cfg = runner.settings()
    require(read(root/'plan.json') == cfg, 'Protocol drift')
    logs, index = batches(root, cfg)
    old, focus, cuts, files = references()
    records, choices, comparisons, pairs, cases = [], [], [], [], []
    for j in cfg['tasks']:
        p, k = problem(j), j['key']
        paired = []
        for arm in cfg['arms']:
            path = route(root, arm, j)
            rec = read(path)
            require(index[arm, k] == dict(key=k, sha256=sha(path), wall=rec['wall'], cpu=rec['cpu'],
                                          cutoff=rec['cutoff']), path)
            row, plans = examine(p, j, arm, rec)
            row.update(old_cut=int(k in cuts), focus=int(k in focus),
                       same_map_focus=int(k in focus and focus[k]['changed_orders'] == '0'))
            reference = old[arm, k]
            control = old[arm, k.replace('_joint', '_sequential')]
            before = panel.compare(j, row, dict(reference, policy='previous'))
            after = panel.compare(j, row, control)
            comparisons.extend([before, after])
            row.update(previous=reference['cost'], control=control['cost'], vs_previous=before['result'],
                       vs_control=after['result'], saved=before['saving'], saving=after['saving'],
                       vs_control_same_map=int(after['changed_orders'] == 0))
            paired.append(row)
            records.append(row)
            choices.extend(plans)
            if k in focus or k in cuts:
                previous = route(REFERENCE, arm, j)
                require(sha(previous) == files[previous.relative_to(REFERENCE).as_posix()], previous)
                original = read(previous)['result']
                current = rec['result']
                require(abs(measure(p.with_options(pool_max=j['cap'], free_assignment=True), original, j)['objective']
                            - reference['cost']) < EPS, k)
                cases.append(dict(row, old_changed_orders=focus.get(k, {}).get('changed_orders'),
                                  changed_assignment=before['changed_orders'], e1_saved=-before['e1'],
                                  e2_saved=-before['e2'], pool_saved=-before['pool_cost'],
                                  changed_pairs=int(load_pairs(original) != load_pairs(current)),
                                  changed_queues=int(van_order(original) != van_order(current)),
                                  changed_trucks=int(original['e1_trips'] != current['e1_trips']),
                                  before_polish_vs_control=outcome(row['before_polish']-row['control']),
                                  without_second_vs_control=outcome(row['first_polished']-row['control'])))
        pair = panel.repeat(j, *paired)
        for name in ('slots', 'candidates_id', 'locked_start', 'source'):
            pair['same_'+name] = int(paired[0][name] == paired[1][name])
        pairs.append(pair)
    require(len(cases) == 2*len(set(focus) | cuts) and len(choices) >= len(records), 'Target coverage')
    # Keep the two earlier V10 slices with their own original timings and comparators.
    full = [r for r in comparisons if r['benchmark'] == 'sequential']
    for j in read(ARCHIVE/'panel.json')['tasks']:
        if j['orders'] == 50 and j['scenario'] != 'tight' and j['policy'] == 'joint':
            for arm in cfg['arms']:
                k = j['key']
                full.append(panel.compare(j, old[arm, k], old[arm, k.replace('_joint', '_sequential')]))
    require(len(full) == len({(r['arm'], r['key']) for r in full}) == 2520, 'Incomplete panel')
    changed = [t for t in pairs if not all(v for k, v in t.items() if k.startswith('same_'))]
    losses = list(panel.persistent(comparisons))
    flags = [r for r in records if r['late'] or r['cutoff'] or r['slots'] != 2 or not r['initial']
             or r['vs_previous'] == 'loss' or r['vs_control'] == 'loss']
    stats = dict(runs=len(records), pairs=len(pairs), trials=len(choices),
                 seconds=timings([t['wall'] for t in records]), seed=timings([t['seed_seconds'] for t in records]),
                 iterations=max(t['iterations'] for t in records), peak_load=max(t['peak_load'] for t in logs),
                 workers=dict(Counter(t['slots'] for t in logs)), total_wait=sum(t['wait'] for t in logs),
                 seed_incomplete=sum(t['attempts'] != t['planned'] for t in records),
                 locked_initial=sum(bool(t['locked_start']) for t in records),
                 dual=sum(t['slots'] == 2 for t in records), selected=dict(Counter(t['source'] for t in records)),
                 differences=len(changed), persistent=dict(Counter(t['benchmark'] for t in losses)),
                 **{field: sum(t[field] for t in records) for field in
                    ('initial', 'feasible', 'cutoff', 'seed_cut', 'locked_seed_cut', 'late',
                     'focus', 'same_map_focus', 'old_cut')},
                 **{k: sum(t[k] for t in pairs) for k in pairs[0] if k.startswith('same_')})
    stats['passed'] = not (flags or changed or stats['iterations'] > cfg['iterations'] or stats['seed_incomplete'])
    template = dict(comparisons[0], reverse_gap=0, reverse_main='', reverse_changed_orders=0)
    tables = {'runs.csv': csv(records), 'pairs.csv': csv(pairs), 'focus.csv': csv(cases),
              'diagnostics.csv': csv(list(diagnostics(records))),
              'comparisons.csv': csv(comparisons), 'groups.csv': csv(list(panel.summarize(comparisons))),
              'panel.csv': csv(list(panel.summarize(full))), 'candidates.csv': csv(choices),
              'admission.csv': csv(logs), 'flagged.csv': table(flags, records[0]),
              'differences.csv': table(changed, pairs[0]), 'persistent.csv': table(losses, template),
              'stability.json': json_bytes(stats)}
    return tables, stats


def report(root, check=False):
    tables, stats = replay(root)
    seal(root, tables, ('audit_v11', 'audit_panel_acceptance', 'audit_gap', 'audit_routes', 'audit_reuse',
                        'audit_stable_freight', 'verify_phase8_caps', 'verify_strict'), check)
    print(stats, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    report(args.root, args.check)
