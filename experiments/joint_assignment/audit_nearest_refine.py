"""Validate the full nearest-site prefix and changes for the entire 20-order panel."""
import argparse
from collections import Counter
from math import inf
from pathlib import Path

from models.common.cycle.assignment import input_assignment
from tools.data.build_jakarta_v2 import json_bytes, rows
from . import audit_acceptance, audit_fair, audit_nearest_recovery as recovery, nearest_refine as policy
from .audit_gap import csv, excess, matrices, outcome, DATA
from .audit_routes import measure
from .audit_stable_freight import seal, table, timings
from .common import EPS
from .gap_panel import problem, read, require, route, sha
from .stable_seed import identity, signature


def check(rec, j, arm, p, cfg, prior, historical):
    k = j['key']
    prefix = rec['prefix']
    before = recovery.check(dict(prefix, job=j, arm=arm), j, arm, p, cfg)
    q = p.with_options(free_assignment=False, pool_max=j['cap'])
    r = rec['result']
    old = prefix['result']
    info, previous = r['info'], old['info']
    d = info['dispatch']
    require(rec['arm'] == arm and rec['job'] == j and not rec['cutoff']
            and 0 < prefix['wall'] <= rec['search_seconds'] < cfg['seconds']-cfg['margin']
            and rec['search_seconds'] <= info['runtime'] <= rec['wall'] <= cfg['seconds']
            and 0 < prefix['cpu'] <= rec['cpu'] <= rec['wall']+.01
            and info['method'] == r['solver'] == 'nearest_refine' and r['solver_module'] == policy.__name__
            and not info['free_assignment'] and r['assignment'] == input_assignment(q)
            and info['partial_collection'] and info['seed'] == cfg['seed']
            and identity(r, q) == rec['final_id'] and r['feasible'], k)
    shapes = rec['shapes']
    require([s['shape'] for s in shapes] == [list(s) for s in policy.search.sizes(q)]
            and all(type(n) is int and n >= 0 for n in d.values())
            and d['plans'] == sum(s['generated'] for s in shapes)
            and d['evaluated'] == d.get('projections', 0)+d.get('decodes', 0)
            and d.get('decodes', 0) == sum(s['feasible'] for s in shapes)
            and d.get('projections', 0) <= len(policy.search.MODES)*sum(s['tested'] for s in shapes)
            and info['iterations'] == previous['iterations']+d['plans']+d['evaluated'] <= cfg['iterations']
            and info['evaluations'] == previous['evaluations']+d['evaluated'] <= cfg['iterations'], k)
    best, winner = before['cost'], ''
    for s in shapes:
        require(0 <= s['feasible'] <= s['tested'] <= min(cfg['keep'], s['generated'])
                and s['generated'] <= cfg['layouts'] and (s['best'] is not None) == bool(s['feasible'])
                and sum(s['shape']) == j['boxes'] and max(s['shape']) <= j['cap'], k)
        if s['feasible'] and s['best'] < best-EPS:
            best, winner = s['best'], '+'.join(map(str, s['shape']))
    hist = info['incumbent_history']
    pos = len(previous['incumbent_history'])
    require(hist[:pos] == previous['incumbent_history'], k)
    at, cost = prefix['wall'], before['cost']
    for item in hist[pos:]:
        require(item['stage'] == 'turnover' and item['objective'] < cost-EPS
                and at <= item['seconds'] <= rec['search_seconds'], k)
        cost, at = item['objective'], item['seconds']
    final = measure(q, r, j)
    start = measure(q, old, j)
    require(abs(cost-best) < EPS and abs(info['objective']-best) < EPS and abs(final['objective']-best) < EPS
            and (winner or before['final_id'] == rec['final_id']), k)
    if winner:
        loads = [sum(len(e['order_ids']) for e in t['events'] if e['kind'] == 'd') for t in r['e1_trips']]
        picks = [sum(len(e['order_ids']) for e in t['events'] if e['kind'] == 'p') for t in r['e1_trips']]
        require(winner == '+'.join(map(str, loads)) and picks[:-1] == loads[1:] and
                picks[-1] == loads[0] and len({t['vehicle_id'] for t in r['e1_trips']}) == 1, k)
    base = measure(q, historical, j)
    require(abs(base['objective']-float(prior['v1_cost'])) < EPS, k)
    diff = excess(j, base, final)
    delta = excess(j, start, final)
    same = before['final_id'] == prior[arm+'_final_id'] and before['work_id'] == prior[arm+'_work_id']
    return dict(key=k, case=j['case'], arm=arm, pct=j['labels'][0], cap=j['cap'], focus=int(prior['vs_v1']=='loss'),
                missing=before['missing_start'], old_miss=int(prior['historical_failed']), v1=base['objective'],
                prefix_match=int(same), prefix_cost=before['cost'], prefix_id=before['final_id'],
                prefix_work=before['work_id'], prefix_wall=prefix['wall'], final_id=rec['final_id'],
                work_id=signature([before['work_id'], shapes, d]), cost=best, choice=winner,
                saving=before['cost']-best, result=outcome(best-before['cost']), vs_v1=outcome(best-base['objective']),
                v1_saving=base['objective']-best, e1_vs_v1=diff['e1'], e2_vs_v1=diff['e2'], pool_vs_v1=diff['pool_cost'],
                e1=delta['e1'], e2=delta['e2'], pool_cost=delta['pool_cost'], pool=final['pool'],
                trucks=final['trucks'], vans=final['vans'], iterations=info['iterations'], evaluations=info['evaluations'],
                wall=rec['wall'], cpu=rec['cpu'], cutoff=int(rec['cutoff']))


def summaries(runs):
    for arm in policy.fair_panel.ARMS:
        for group in ('all', 100, 80, 60, 50, 'focus', 'old_miss'):
            data = [r for r in runs if r['arm']==arm and (group in ('all', r['pct']) or r.get(group)==1)]
            for method, name in (('result', 'prefix_cost'), ('vs_v1', 'v1')):
                results = Counter(t[method] for t in data)
                base, new = (sum(t[k] for t in data) for k in (name, 'cost'))
                yield dict(arm=arm, group=group, benchmark=name, n=len(data), win=results['win'],
                           tie=results['tie'], loss=results['loss'], base=base, new=new, saving=base-new,
                           percent=100*(base-new)/base)


def verify(root):
    cfg = policy.plan()
    require(cfg == read(root/'plan.json') and len(list(root.glob('*/routes/*.json'))) == 280, 'Panel')
    old = {t['key']: t for t in rows(policy.PREVIOUS/'audit/pairs.csv')}
    v1 = audit_acceptance.reference()
    pairs, runs, index = [], [], {}
    for j in cfg['tasks']:
        k = j['key']
        p = problem(j)
        matrices(p, rows(DATA/j['file']))
        name = 'routes/'+k+'.json'
        base = audit_acceptance.BASE/name
        require(sha(base) == v1[name], name)
        historical = read(base)
        require(historical['job'] == j, name)
        pair = dict(key=k, pct=j['labels'][0], focus=int(old[k]['vs_v1']=='loss'), v1=old[k]['v1_cost'])
        for arm in cfg['arms']:
            path = route(root, arm, j)
            rec = read(path)
            row = check(rec, j, arm, p, cfg, old[k], historical['result'])
            runs.append(row)
            index[arm, k] = dict(wall=rec['wall'], cpu=rec['cpu'], cutoff=rec['cutoff'], sha256=sha(path))
            pair.update({arm+'_'+field: row[field] for field in
                         ('prefix_cost', 'cost', 'result', 'vs_v1', 'choice', 'final_id', 'work_id', 'wall')})
        for field in ('cost', 'result', 'vs_v1', 'choice', 'final_id', 'work_id'):
            pair['same_'+field] = int(pair['forward_'+field] == pair['reverse_'+field])
        pairs.append(pair)
    admission = audit_fair.check_waves(root, cfg, 'dispatch', index)
    focus = [t for t in runs if t['focus']]
    require(len(focus) == 10 and len(old) == len(pairs) == 140, 'Panel or focus')
    stats = dict(pairs=len(pairs), verified=len(runs), cutoff=sum(t['cutoff'] for t in runs),
                 match=sum(t['prefix_match'] for t in runs),
                 same={k: sum(t[k] for t in pairs) for k in pairs[0] if k.startswith('same_')},
                 seconds=timings([t['wall'] for t in runs]), max_iterations=max(t['iterations'] for t in runs),
                 waves=len(admission), max_load=max(t['peak_load'] for t in admission),
                 slots=dict(Counter(str(t['n']) for t in admission)))
    stats['stable'] = all(v == len(pairs) for v in stats['same'].values()) and not stats['cutoff']
    stats['accepted'] = (stats['stable'] and stats['match'] == len(runs)
                         and all(t['vs_v1'] != 'loss' and t['result'] != 'loss' for t in runs))
    tables = {'pairs.csv': csv(pairs), 'runs.csv': csv(runs), 'focus.csv': csv(focus),
              'groups.csv': csv(list(summaries(runs))), 'admission.csv': csv(admission),
              'losses.csv': table([t for t in runs if t['vs_v1'] == 'loss'], runs[0]),
              'stability.json': json_bytes(stats)}
    return tables, stats


def report(root, check_files=False):
    tables, stats = verify(root)
    seal(root, tables, ('audit_nearest_refine', 'audit_nearest_recovery', 'audit_acceptance', 'audit_routes',
                        'audit_search', 'audit_fair', 'audit_stable_freight'), check_files)
    print(stats, flush=True)
    require(stats['accepted'], 'Review remaining regressions and repeatability')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    report(args.root, args.check)
