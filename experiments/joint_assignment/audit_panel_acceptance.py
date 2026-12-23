"""Reconstruct paired cost, timing and stability across the three M6 development scenarios."""
import argparse
from collections import Counter
from pathlib import Path

from models.common.cycle.assignment import input_assignment
from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_acceptance, audit_fair, audit_retained, panel_acceptance as run
from .audit_gap import DATA, check_first, csv, matrices, outcome
from .audit_routes import measure
from .audit_stable_freight import seal, table, timings
from .common import EPS
from .fair_panel import ARMS, key
from .gap_panel import ARCHIVE, caps, problem, read, require, route, sha
from .stable_seed import identity, signature
from .verify_phase8_caps import check_solution
from .verify_phase8_pilot import truck_stats

POLICIES = ('fixed', 'sequential', 'joint')
SCENARIOS = ('strict', 'tight', 'mixed')


def log_record(rec, path, cfg, stage):
    wall = rec['wall']
    return dict(key=rec['job']['key'], sha256=sha(path), wall=wall-rec.get('first_seconds', 0.), cpu=rec['cpu'],
                cutoff=rec['cutoff'], late=wall > cfg['freight_seconds' if stage=='freight' else 'seconds'],
                feasible=bool(rec['result']['feasible']))


def admissions(root, cfg, stage, index):
    result, slow = [], False
    todo = [(a, j['key']) for a in ARMS for j in run.order(cfg, stage, a)]
    require(len(todo) == len(index), stage)
    for i, path in enumerate(sorted((root/stage).glob('*.json'))):
        w = read(path)
        slots, a = w['slots'], w['arm']
        audit_fair.check_admission(w)
        batch = [(a, t['key']) for t in w['results']]
        require(path.name == f'{i:04}.json' and w['slow'] == slow and todo and todo[0] == (a, w['next_key'])
                and batch == [x for x in todo[:slots*cfg['chunk']] if x[0]==a], path)
        for k, row in zip(batch, w['results']):
            require(index[k] == row and 0 < row['wall'] <= w['elapsed'], k)
        for slot in range(slots):
            require(sum(t['wall'] for t in w['results'][slot::slots]) <= w['elapsed']+.001, path)
        result.append(dict(stage=stage, arm=a, batch=i, n=len(batch), slots=slots, wait=w['wait'],
                           elapsed=w['elapsed'], peak_load=max(t['load'] for t in w['readings']),
                           last_busy=w['readings'][-1]['busy'], slow=int(slow)))
        slow = not slots or run.slow_after(w['results'])
        del todo[:len(batch)]
    require(not todo and result[-1]['slots'], stage)
    return result


def archives(cfg):
    indexes, records = {}, {}
    for folder in run.SLICES:
        require(sha(folder/'evidence/files.json') == cfg['previous'][folder.name], folder)
        indexes[folder] = read(folder/'evidence/files.json')
        records[folder] = {(t['arm'], t['key']): t for t in rows(folder/'audit/runs.csv')}
    return indexes, records


def freight(root, jobs, cfg, indexes):
    paid, data, index = {}, [], {}
    for j in jobs:
        if j['policy'] != 'sequential' or j['cap'] != j['boxes']:
            continue
        folder = run.archive(j)
        p = problem(j)
        matrices(p, rows(DATA/j['file']))
        q = p.with_options(pool_max=p.total, free_assignment=True, objective='transport')
        row = dict(input=key(j), orders=j['orders'], scenario=j['scenario'], source=(folder or root).name)
        for a in ARMS:
            parent = (folder or root)/a
            path = caps.first_path(parent, j)
            first, code = check_first(parent, j, p)
            r = first['result']
            info = r['info']
            require(first['arm'] == a and r['feasible'] and first['final_id'] == identity(r, q)
                    and info['partial_collection'] and info['objective_mode'] == 'transport'
                    and abs(info['objective']-info['transport_cost']) < EPS and 0 < first['cpu'] <= first['wall']+.01
                    and max(info['iterations'], info['evaluations']) <= cfg['freight_iterations'], path)
            if folder:
                require(code == indexes[folder][path.relative_to(folder).as_posix()], path)
                work = first['work']
            else:
                work = info['dispatch']
                require(first['job'] == j and info['method'] == r['solver'] == 'panel_freight'
                        and r['solver_module'] == run.panel_search.__name__
                        and 0 < first['search_seconds'] <= info['runtime'] <= first['wall']
                        and info['iterations'] == info['evaluations']+work.get('alns_tried', 0)
                        and info['evaluations'] == work['evaluated'] == sum(work.get(k, 0)
                                                                           for k in ('supply', 'projections', 'decodes'))
                        and work.get('layouts', 0) <= run.panel_search.FREIGHT_LAYOUTS, path)
                index[a, j['key']] = log_record(first, path, cfg, 'freight')
            paid[a, key(j)] = first, code
            row.update({a+'_'+k: v for k, v in dict(seconds=first['wall'], cost=info['objective'],
                       assignment=signature(r['assignment']), final_id=first['final_id'], sha256=code,
                       cutoff=int(first['cutoff']), late=int(first['wall'] > cfg['freight_seconds']),
                       work=signature(work)).items()})
        require(row['forward_sha256'] != row['reverse_sha256'], key(j))
        for field in ('assignment', 'final_id', 'work'):
            row['same_'+field] = int(row['forward_'+field] == row['reverse_'+field])
        row['same_cost'] = int(abs(row['forward_cost']-row['reverse_cost']) < EPS)
        data.append(row)
    require(len(paid) == 630 and len(data) == 315, 'First-stage scope')
    return paid, data, admissions(root, cfg, 'freight', index)


def measure_prefix(rec, j, arm, p, cfg, first, code):
    before, r = rec['prefix'], rec['result']
    extra = dict(first_sha256=code) if first else {}
    row, _, _, phases = audit_acceptance.replay(dict(before, job=j, repeat=ARMS.index(arm)+1, **extra), j,
                                                ARMS.index(arm)+1, p, first, code, cfg)
    k = j['key']
    old = before['result']['info']
    info, paid = r['info'], first['result']['info'] if first else {}
    d = info['dispatch']
    shapes = rec['shapes']
    require(before['first_seconds'] == rec['first_seconds'] == (first['wall'] if first else 0.)
            and rec.get('first_sha256') == code and ('first_sha256' in rec) == bool(first), k)
    require(before['wall'] <= rec['search_seconds']+EPS and rec['search_seconds'] <= rec['wall']
            and info['method'] == r['solver'] == 'panel_dispatch' and r['solver_module'] == run.panel_search.__name__
            and d['plans'] == sum(s['generated'] for s in shapes)
            and d['evaluated'] == d.get('decodes', 0)+d.get('projections', 0)
            and d.get('decodes', 0) == sum(s['feasible'] for s in shapes)
            and info['evaluations'] == old['evaluations']+paid.get('evaluations', 0)+d['evaluated']
            and info['iterations'] == old['iterations']+paid.get('iterations', 0)+d['evaluated']+d['plans'], k)
    assignment = (before['result']['assignment'] if before['result']['feasible'] else
                  first['result']['assignment'] if first else input_assignment(p))
    q = p.with_options(pool_max=j['cap']).assigned(assignment)
    required = [list(s) for s in run.panel_search.turnover_search.sizes(q)] if j['orders']<=20 else []
    require((rec['cutoff'] or required == [s['shape'] for s in shapes]) and
            (rec['cutoff'] or not (row['cutoffs'] or row['seed_timeout'] or before['construction'].get('recovery_cutoff')))
            and (not r['feasible'] or assignment == r['assignment']), k)
    price = old.get('objective')
    for s in shapes:
        require(0 <= s['feasible'] <= s['tested'] <= min(s['generated'], run.panel_search.turnover_search.KEEP)
                and s['generated'] <= run.panel_search.turnover_search.MAX_PLANS
                and (s['best'] is not None) == bool(s['feasible']), k)
        if s['feasible'] and (price is None or s['best'] < price-EPS):
            price = s['best']
    require((price is None) == (not r['feasible']) and
            (price is None or abs(info['objective']-price) < EPS), k)
    work = signature([old['iterations'], old['evaluations'], before['locked_evaluations'],
                      {k: v for k, v in before['construction'].items() if k != 'initial'},
                      {k: v for k, v in old['dispatch'].items() if k!='stages' and not k.endswith(('_seconds', '_wall'))},
                      [{k: v for k, v in t.items() if k not in ('seconds', 'repeat')} for t in phases], shapes, d])
    return row['initial_id'], work, old.get('objective'), 'v5'


def saved_prefix(rec, j, q, folder, ref, first, code):
    prefix = rec['prefix']
    if folder.name == run.NEAREST.name:
        raw = prefix['prefix']['construction']
        start = raw.get('initial')
        if not start:
            start = prefix['runs'][0]['initial']
        measure(q, start, j, True)
        return identity(start, q), ref['work_id'], prefix['result']['info']['objective'], 'recovery' if not raw.get('initial') else 'v5'
    if first:
        require(rec['first_sha256'] == code and rec['first_seconds'] == first['wall'], j['key'])
    val = prefix['result']
    initial = measure(q, val, j, True)
    return identity(val, q), signature(audit_retained.fingerprints(rec)), initial['objective'], 'v10' if not first else 'v9'


def run_record(rec, j, arm, p, cfg, first, code, folder=None, ref=None):
    r, k, policy = rec['result'], j['key'], j['policy']
    info = r['info']
    q = p.with_options(pool_max=j['cap'], free_assignment=policy=='joint')
    if first:
        q = q.assigned(first['result']['assignment'])
    require(rec['job'] == j and rec['arm'] == arm and (policy=='sequential') == bool(first)
            and info['seed'] == j['seed'] and info['partial_collection'] and info['objective_mode']=='total_cost'
            and info['free_assignment'] == (policy=='joint') and info['pool_max'] == j['cap']
            and rec.get('first_seconds', 0.) == (first['wall'] if first else 0.)
            and 0 < rec['cpu'] <= rec['wall']+.01, k)
    if folder:
        require(float(ref['wall']) == rec['wall'] and ref['final_id'] == rec['final_id'] and
                abs(float(ref.get('objective', ref.get('cost')))-info['objective']) < EPS, k)
        start, work, before, method = saved_prefix(rec, j, q, folder, ref, first, code)
    else:
        start, work, before, method = measure_prefix(rec, j, arm, p, cfg, first, code)
    seed = rec['prefix'].get('construction', {})
    record = dict(arm=arm, key=k, case=j['case'], policy=policy, pct=j['labels'][0], cap=j['cap'],
                  scenario=j['scenario'], orders=j['orders'], boxes=j['boxes'],
                  source=folder.name if folder else 'fresh', solver=r['solver'], first_sha256=code,
                  start_source=method, start_id=start, initial=int(bool(start)), before=before, work_id=work,
                  seed_trials=sum(seed.get('attempts', [])) if seed else None, seed_timeout=seed.get('timeout'),
                  seed_plans=sum(seed.get('planned', [])) if seed else None,
                  first_seconds=rec.get('first_seconds', 0.), wall=rec['wall'], cpu=rec['cpu']+(first['cpu'] if first else 0.),
                  late=int(rec['wall'] > cfg['seconds']), cutoff=int(rec['cutoff']), iterations=info['iterations'],
                  evaluations=info['evaluations'], excess_work=int(max(info['iterations'], info['evaluations']) > cfg['iterations']),
                  feasible=int(r['feasible']), final_id=rec['final_id'], cost=None, assignment=None, e1=None, e2=None,
                  pool=None, trucks=None, vans=None, peak_boxes=None, peak_kg=None,
                  truck_boxes=round(q.fleet.e1_volume_cap/q.fleet.container_volume), truck_kg=q.fleet.e1_weight_cap)
    if r['feasible']:
        val = measure(q, r, j)
        require(identity(r, q) == rec['final_id'] and (q.free_assignment or r['assignment'] == input_assignment(q))
                and abs(info['objective']-val['objective']) < EPS and (before is None or val['objective'] <= before+EPS), k)
        loads = truck_stats(q, r, r['assignment'])
        record.update(peak_boxes=round(max(loads['max_full_vol'], loads['max_empty_vol'])*record['truck_boxes']),
                      peak_kg=max(loads['max_full_kg'], loads['max_empty_kg'])*record['truck_kg'],
                      cost=val['objective'], assignment=val['assignment'], e1=val['e1_km']*j['e1_rate'],
                      e2=val['e2_km']*j['e2_rate'], pool=val['pool'], trucks=val['trucks'], vans=val['vans'])
        require(abs(record['e1']+record['e2']+.28*record['pool']+.10*j['boxes']-record['cost']) < EPS, k)
    else:
        require(check_solution(q, r, k) is None and rec['final_id'] is None and before is None, k)
    return record


def compare(j, joint, control):
    out = dict(arm=joint['arm'], key=j['key'], case=j['case'], scenario=j['scenario'], orders=j['orders'],
               cap=j['cap'], pct=j['labels'][0], benchmark=control['policy'], joint=joint['cost'], control=control['cost'],
               comparable=int(joint['feasible'] and control['feasible']), result='unpaired', saving=None,
               changed_orders=None, e1=None, e2=None, pool_cost=None, main=None)
    if out['comparable']:
        saving = control['cost']-joint['cost']
        changed = sum(a != b for a, b in zip(joint['assignment'].split('|'), control['assignment'].split('|'), strict=True))
        out.update(result=outcome(-saving), saving=saving, changed_orders=changed, e1=joint['e1']-control['e1'],
                   e2=joint['e2']-control['e2'], pool_cost=.28*(joint['pool']-control['pool']))
        require(abs(out['e1']+out['e2']+out['pool_cost']+saving)<EPS, j['key'])
        if saving < -EPS:
            out['main'] = max(('e1', 'e2', 'pool_cost'), key=out.get)
    return out


def repeat(j, left, right):
    row = dict(key=j['key'], case=j['case'], scenario=j['scenario'], orders=j['orders'], pct=j['labels'][0],
               cap=j['cap'], policy=j['policy'], forward_cost=left['cost'], reverse_cost=right['cost'])
    valid = left['feasible'] and right['feasible']
    row.update(same_cost=int(valid and abs(left['cost']-right['cost']) < EPS),
               same_start=int(bool(left['start_id']) and left['start_id']==right['start_id']),
               same_work=int(left['work_id']==right['work_id']), same_assignment=int(valid and left['assignment']==right['assignment']),
               same_final=int(valid and left['final_id']==right['final_id']))
    return row


def summarize(data):
    groups = {}
    for r in data:
        for s, n, c in [('all', 0, 0), (r['scenario'], r['orders'], 0),
                        (r['scenario'], r['orders'], r['pct'])]:
            groups.setdefault((r['arm'], r['benchmark'], s, n, c), []).append(r)
    for (arm, b, scenario, orders, pct), group in groups.items():
        matched = [t for t in group if t['comparable']]
        count = Counter(t['result'] for t in group)
        x, y = (sum(t[k] for t in matched) for k in ('joint', 'control'))
        yield dict(arm=arm, benchmark=b, scenario=scenario, orders=orders, pct=pct, n=len(group), matched=len(matched),
                   win=count['win'], tie=count['tie'], loss=count['loss'], missing=count['unpaired'], joint=x,
                   control=y, saving=y-x, percent=100*(y-x)/y if y else None,
                   passed=int(len(group)==len(matched) and x <= y+EPS))


def persistent(data):
    reverse = {(r['key'], r['benchmark']): r for r in data if r['arm']=='reverse'}
    for row in data:
        if row['arm'] != 'forward':
            continue
        other = reverse[row['key'], row['benchmark']]
        if row['result'] == other['result'] == 'loss':
            yield dict(row, reverse_gap=-other['saving'], reverse_main=other['main'],
                       reverse_changed_orders=other['changed_orders'])


def fleet_pairs(records):
    """Measure the capacity actually required by the ordinary solution on the tighter fleet."""
    ordinary = {(t['arm'], t['case'], t['cap'], t['policy']): t for t in records if t['scenario']=='strict'}
    for t in records:
        if t['scenario'] != 'tight':
            continue
        old = ordinary[t['arm'], t['case'], t['cap'], t['policy']]
        ok = old['feasible'] and t['feasible']
        yield dict(arm=t['arm'], case=t['case'], orders=t['orders'], pct=t['pct'], policy=t['policy'],
                   ordinary=old['cost'], tight=t['cost'], same_final=int(ok and old['final_id']==t['final_id']),
                   same_cost=int(ok and abs(old['cost']-t['cost']) < EPS),
                   ordinary_boxes=old['peak_boxes'], ordinary_kg=old['peak_kg'],
                   tight_boxes=t['peak_boxes'], tight_kg=t['peak_kg'], limit_boxes=t['truck_boxes'], limit_kg=t['truck_kg'],
                   exceeds=int(old['peak_boxes']>t['truck_boxes'] or old['peak_kg']>t['truck_kg']+EPS)
                   if old['feasible'] else None)


def gather(root, cfg, panel, paid, indexes, prior):
    records, pairs, comparisons, index = [], [], [], {}
    for i in range(0, len(panel), 3):
        group = panel[i:i+3]
        j = group[-1]
        require(tuple(t['policy'] for t in group) == POLICIES and
                all(key(t)==key(j) and t['cap']==j['cap'] and t['sha256']==j['sha256'] for t in group), j['key'])
        p = problem(j)
        by = {a: {} for a in ARMS}
        for task in group:
            k, policy = task['key'], task['policy']
            folder = run.archive(task)
            for arm in ARMS:
                path = route(folder or root, arm, task)
                raw = read(path)
                ref = None
                if folder:
                    require(sha(path) == indexes[folder][path.relative_to(folder).as_posix()], path)
                    ref = prior[folder][arm, k]
                else:
                    index[arm, k] = log_record(raw, path, cfg, 'dispatch')
                first, code = paid[arm, key(task)] if policy=='sequential' else (None, None)
                result = run_record(raw, task, arm, p, cfg, first, code, folder, ref)
                records.append(result)
                by[arm][policy] = result
            pairs.append(repeat(task, *(by[a][policy] for a in ARMS)))
        for arm in ARMS:
            for b in ('fixed', 'sequential'):
                comparisons.append(compare(j, by[arm]['joint'], by[arm][b]))
    return records, pairs, comparisons, admissions(root, cfg, 'dispatch', index)


def metrics(records, pairs, data, groups, losses, inputs):
    stats = dict(runs=len(records), paired=len(pairs), comparisons=len(data), fresh=sum(t['source']=='fresh' for t in records),
                 feasible=sum(t['feasible'] for t in records), initial=sum(t['initial'] for t in records),
                 recovery_start=sum(t['start_source']=='recovery' for t in records), seconds=timings([t['wall'] for t in records]))
    for field in ('late', 'cutoff', 'excess_work'):
        stats[field] = sum(t[field] for t in records)
    stats['max_iterations'] = max(t['iterations'] for t in records)
    stats['max_evaluations'] = max(t['evaluations'] for t in records)
    stats['freight'] = dict(n=len(inputs), same_route=sum(r['same_final_id'] for r in inputs),
                            same_assignment=sum(r['same_assignment'] for r in inputs),
                            same_work=sum(r['same_work'] for r in inputs), same_cost=sum(r['same_cost'] for r in inputs),
                            seconds=timings([r[a+'_seconds'] for a in ARMS for r in inputs]),
                            cutoff=sum(r[a+'_cutoff'] for r in inputs for a in ARMS),
                            late=sum(r[a+'_late'] for r in inputs for a in ARMS))
    stats['repeat'] = {}
    for policy in POLICIES:
        block = [t for t in pairs if t['policy']==policy]
        times = [t['wall'] for t in records if t['policy']==policy]
        stats['repeat'][policy] = dict(n=len(block), seconds=timings(times),
                                      **{k:sum(t[k] for t in block) for k in block[0] if k.startswith('same_')})
    stats['persistent'] = {b:sum(r['benchmark']==b for r in losses) for b in POLICIES[:2]}
    tight = [t for t in losses if t['scenario']=='tight' and t['orders']==50]
    stats['tight50_persistent'] = len(tight)
    blocks = [t for t in groups if t['pct']]
    require(len(blocks)==144 and all(t['n']==35 for t in blocks), 'Expected 36 strata, 2 benchmarks, 2 directions')
    stats['failed_groups'] = sum(not t['passed'] for t in blocks)
    # The historical gate asks for an initial solution. A successful second
    # constructor after a failed V5 start is disclosed separately here.
    coverage = stats['feasible']==stats['initial']==len(records) and not stats['recovery_start']
    budget = not (stats['late'] or stats['excess_work'] or stats['freight']['late'])
    repeatable = (all(t['same_start'] and t['same_final'] and t['same_assignment'] and t['same_cost']
                      for t in pairs) and stats['freight']['same_route']==len(inputs))
    results = (coverage, budget, repeatable, not stats['failed_groups'], not tight)
    stats['gates'] = dict(zip(run.GATES, results, strict=True))
    stats['complete_work'] = (not stats['cutoff'] and not stats['freight']['cutoff'] and
                              all(t['same_work'] for t in pairs) and all(t['same_work'] for t in inputs))
    stats['accepted'] = all(results) and stats['complete_work']
    return stats


def verify(root):
    cfg = run.plan()
    require(cfg == read(root/'plan.json') and len(list(root.glob('*/routes/*.json')))==6160 and
            len(list(root.glob('*/transport/*.json')))==490, 'Incomplete matrix or changed protocol')
    panel = read(ARCHIVE/'panel.json')['tasks']
    indexes, prior = archives(cfg)
    paid, inputs, logs = freight(root, panel, cfg, indexes)
    records, pairs, data, logs2 = gather(root, cfg, panel, paid, indexes, prior)
    require(len(records)==7560 and len(pairs)==3780 and len(data)==5040 and
            len({(t['arm'], t['key']) for t in records})==7560, 'Policy matrix')
    groups, losses = list(summarize(data)), list(persistent(data))
    stats = metrics(records, pairs, data, groups, losses, inputs)
    batches = logs+logs2
    stats['new_batches'] = dict(n=len(batches), slots=dict(Counter(str(t['slots']) for t in batches)),
                                peak_load=max(t['peak_load'] for t in batches))
    different = [r for r in pairs if not all(v for k, v in r.items() if k.startswith('same_'))]
    flagged = [t for t in records if t['cutoff'] or t['late'] or t['excess_work'] or
               not t['feasible'] or not t['initial'] or t['start_source']=='recovery']
    tables = {'runs.csv': csv(records), 'pairs.csv': csv(pairs), 'comparisons.csv': csv(data),
              'groups.csv': csv(groups), 'admission.csv': csv(batches), 'freight.csv': csv(inputs),
              'fleet.csv': csv(list(fleet_pairs(records))),
              'persistent.csv': table(losses, dict(data[0], reverse_gap=0, reverse_main='', reverse_changed_orders=0)),
              'differences.csv': table(different, pairs[0]), 'flagged.csv': table(flagged, records[0]),
              'stability.json': json_bytes(stats)}
    return tables, stats


def report(root, check_files=False):
    tables, stats = verify(root)
    seal(root, tables, ('audit_panel_acceptance', 'audit_acceptance', 'audit_search', 'audit_routes', 'audit_fair',
                        'audit_retained', 'audit_stable_freight', 'verify_phase8_pilot', 'verify_phase8_caps',
                        'verify_strict'), check_files)
    print(stats, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    report(args.root, args.check)
