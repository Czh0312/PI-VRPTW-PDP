"""Cap-specific paper comparisons and non-asymptotic price/stock intervals."""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median

from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact.free_bounds import _closure, site_floors
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import rows
from .common import EPS, WASH
from .phase8_caps import PAIRS, load, plan, require
from .phase8_cap_bounds import vans
from .phase8_cap_analysis import compared, summary, partitions, groups
from .verify_phase8_caps import output_files


def paper_floors(p):
    """Ignore returns, pool and cleaning. Only use the forward part of the site relaxation."""
    require(p.pool_max == p.total and p.free_assignment, 'Forward relaxation requires full stock')
    _, records = site_floors(p, physical_bounds(p))
    sites = {o.satellite for o in p.orders}
    mask = sum(1 << i for i, s in enumerate(p.satellites) if s in sites)
    fixed, = [r for r in records if r[0] == mask]
    nearest = max(fixed[3], p.distance_cost['e1']*fixed[1]+p.distance_cost['e2']*vans(p, _closure(p)))
    # Field 4 may use reuse and pool inequalities that are invalid for paper.
    return {'fixed': nearest, 'joint': min(r[3] for r in records)}


def forward_floors(folder):
    """Forward-only lower bound. Neither the pool nor return routes constrain paper."""
    manifest = json.loads((folder/'plan.json').read_bytes())
    require(manifest == plan(manifest['workers']), 'Different input manifest')
    for task in manifest['tasks']:
        if (task['scenario'] not in ('base', 'mixed') or task['policy']!='joint'
                or task['boxes'] != task['cap']):
            continue
        p = load(PAIRS/task['file']).with_options(free_assignment=True)
        for policy, lower in paper_floors(p).items():
            yield dict(case=task['case'], scenario=task['scenario'], policy=policy, transport_lb=lower)


def comparisons(folder):
    papers = {(r['case'], r['scenario'], r['policy']): r for r in rows(folder/'paper/audit/runs.csv')}
    bounds = {(r['case'], r['scenario'], r['policy']): float(r['transport_lb'])
              for r in rows(folder/'paper/bounds/transport.csv')}
    require(len(papers) == len(bounds) == 240, 'Missing paper controls')
    for r in rows(folder/'results/runs.csv'):
        case, scenario, method = r['case'], r['scenario'], r['policy']
        if scenario not in ('base','mixed') or method not in ('fixed','joint'):
            continue
        policy = 'M1' if method=='fixed' else 'M2'
        x = papers[case, scenario, policy]
        tl = bounds[case, scenario, method]
        yield priced_pair(r, x, tl)


def priced_pair(r, x, tl):
    """Cost, stock and break-even intervals for identical assignment rights."""
    case, scenario, method, policy = r['case'], r['scenario'], r['policy'], x['policy']
    require((method, policy) in (('fixed', 'M1'), ('joint', 'M2')) and x['case']==case, r['key'])
    b = int(r['boxes'])
    require(x['boxes']==r['boxes'], r['key'])
    cl = float(r['cost_lb'])
    lb = int(r['pool_lb'])
    entry = dict(case=case, hub=r['hub'], scenario=scenario, policy=method, paper=policy,
                 orders=r['orders'], boxes=b, cap=r['cap'], pct=r['pct'],
                 **compared(x,r), paper_transport_lb=tl, cycle_lb=cl, pool_lb=lb,
                 price_est=None, price_lb=None, price_ub=None, life_est=None, life_lb=None, life_ub=None,
                 saving_lb=None, saving_ub=None, certified=False, stock=None)
    if x['status']=='FEASIBLE':
        tu = float(x['transport'])
        require(tl <= tu+EPS, r['key'])
        entry.update(price_lb=(cl-tu)/b, saving_ub=float(x['objective'])-cl,
                     life_lb=14*lb/(float(x['objective'])-tl-WASH*b))
    if r['status']=='FEASIBLE':
        cu, tr, stock = float(r['objective']), float(r['transport']), int(r['pool'])
        require(tl <= tr+EPS and lb <= stock and cl <= cu+EPS, r['key'])
        margin = tl + (3.10-WASH)*b - tr
        saving = tl + 3.10*b-cu
        entry.update(price_ub=(cu-tl)/b, saving_lb=saving, certified=saving>EPS, stock=stock,
                     life_ub=14*stock/margin if margin>0 else None)
        if x['status']=='FEASIBLE':
            direct = float(x['objective'])-tr-WASH*b
            entry.update(price_est=(cu-tu)/b, life_est=14*stock/direct if direct>0 else None)
            require(entry['price_lb']-EPS <= entry['price_est'] <= entry['price_ub']+EPS, r['key'])
    return entry


def report(data):
    for keys, block in partitions(data, ('scenario','policy','pct')):
        for field, value, group in groups(block):
            metrics = summary(group)
            def numbers(key):
                return [r[key] for r in group if r[key] is not None]
            yield dict(**keys, group=field, value=value, **metrics,
                       certified=sum(r['certified'] for r in group),
                       median_price=median(numbers('price_est')) if numbers('price_est') else None,
                       largest_price_ub=max(numbers('price_ub'), default=None),
                       largest_life_ub=max(numbers('life_ub')) if len(numbers('life_ub'))==len(group) else None)


def stock_intervals(data):
    for keys, block in partitions(data, ('scenario','case','hub','orders','boxes','policy')):
        low = max(r['pool_lb'] for r in block)
        feasible = [r for r in block if r['stock'] is not None]
        upper = min((r['stock'] for r in feasible), default=None)
        econ = min((r['stock'] for r in feasible if r['certified']), default=None)
        yield dict(**keys, pool_lb=low, feasible_ub=upper, economic_ub=econ,
                   feasible_closed=upper==low, economic_closed=econ==low)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--floors', action='store_true')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if args.floors:
        limits = list(forward_floors(args.folder))
        output_files(args.folder/'paper/bounds', {'transport.csv': csv_bytes(limits)}, args.check)
        print(len(limits), 'paper transport floors')
    else:
        selected = list(comparisons(args.folder))
        require(len(selected)==960, 'Expected 120 inputs, 4 pool caps and 2 paper comparisons')
        stock = list(stock_intervals(selected))
        output_files(args.folder/'prices', {'pairs.csv': csv_bytes(selected),
                     'summary.csv': csv_bytes(list(report(selected))), 'stock.csv': csv_bytes(stock)}, args.check)
        print(dict(Counter(r['result'] for r in selected)), 'certified', sum(r['certified'] for r in selected),
              'stock closed', sum(r['economic_closed'] for r in stock))
