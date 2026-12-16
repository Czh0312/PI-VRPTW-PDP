"""Matched changes across the same R01 orders, caps and seed. No route sharing here."""
import argparse
from collections import Counter, defaultdict
from itertools import product
from math import isclose
from pathlib import Path
from statistics import fmean, median, pstdev

from tools.data.build_jakarta_v2 import rows, json_bytes
from .common import EPS
from .phase8_cap_analysis import aggregate, compared, groups, operations, partitions, policies
from .phase8_cap_prices import priced_pair, report, stock_intervals
from .phase8_sensitivity import SEED, WASHES, percentages, require, sha
from .verify_phase8_caps import output_files
from .verify_phase8_sensitivity import csv, read


def estimate(deltas):
    """Two-sided sign-flip sensitivity of a paired change, with all sizes kept in one hub."""
    by_hub = defaultdict(float)
    for hub, diff in deltas:
        by_hub[hub] += diff
    n = len(by_hub)
    if n < 2:
        return {}
    total = sum(by_hub.values())
    tail = sum(abs(sum(a*b for a,b in zip(by_hub.values(), signs))) >= abs(total)-EPS
               for signs in product((-1,1), repeat=n))
    loo = [fmean(d for hub,d in deltas if hub!=excluded) for excluded in by_hub]
    return dict(hubs=n, flip_tail=tail/(2**n), loo_min=min(loo), loo_max=max(loo))


def differences(a, b):
    if not a or not b:
        return None
    x, y = a.split('|'), b.split('|')
    require(len(x)==len(y), 'Mismatched orders')
    return sum(i!=j for i,j in zip(x,y))


def paired(data):
    index = {(r['scenario'],r['case'],r['pct'],r['policy']):r for r in data}
    require(len(index)==len(data), 'Duplicate schedule')
    for pair in policies(data):
        case, level, pct, ref = (pair[k] for k in ('case','scenario','pct','reference'))
        a, b = (index[level,case,pct,m] for m in (ref,'joint'))
        x, y = (index['base',case,pct,m] for m in (ref,'joint'))
        before = compared(x,y)
        pair.update(e1_gain=None, e2_gain=None, stock_gain=None, between_changes=differences(
                    a['assignment'],b['assignment']), reference_changes=differences(x['assignment'],a['assignment']),
                    joint_changes=differences(y['assignment'],b['assignment']), base_gain=before['gain'],
                    reference_cost_change=None, joint_cost_change=None, delta=None)
        if pair['gain'] is not None:
            for key, field, rate in [('e1_gain','e1_km','e1_rate'),('e2_gain','e2_km','e2_rate')]:
                pair[key] = (float(a[field])-float(b[field]))*float(a[rate])
            pair['stock_gain'] = float(a['packaging'])-float(b['packaging'])
            require(isclose(pair['gain'],pair['e1_gain']+pair['e2_gain']+pair['stock_gain'],abs_tol=EPS),case)
            if before['gain'] is not None:
                pair.update(delta=pair['gain']-before['gain'],
                            reference_cost_change=pair['left_cost']-before['left_cost'],
                            joint_cost_change=pair['right_cost']-before['right_cost'])
        yield pair


def matched(pairs):
    for keys, group in partitions(pairs, ('scenario','reference','pct')):
        for field, value, subset in groups(group):
            c = [r for r in subset if r['delta'] is not None]
            d = [r['delta'] for r in c]
            keep = [r for r in c if not r['reference_changes']]
            def avg(name, source=c):
                return fmean(r[name] for r in source) if source else None
            moved = sum(r['between_changes'] for r in c)
            n = sum(int(r['orders']) for r in c)
            yield dict(**keys,group=field,value=value,n=len(subset),common=len(c),base_gain=avg('base_gain'),
                       scenario_gain=avg('gain'),mean_delta=avg('delta'),median_delta=median(d) if d else None,
                       sd_delta=pstdev(d) if d else None,mean_abs_delta=fmean(map(abs,d)) if d else None,
                       positive=sum(v>EPS for v in d),zero=sum(abs(v)<=EPS for v in d),negative=sum(v<-EPS for v in d),
                       reference_cost_change=avg('reference_cost_change'),joint_cost_change=avg('joint_cost_change'),
                       e1_gain=avg('e1_gain'),e2_gain=avg('e2_gain'),stock_gain=avg('stock_gain'),
                       same_reference=len(keep),stable_delta=avg('delta', keep),
                       assignment_diff_pct=100*moved/n if n else None,
                       **estimate([(r['hub'],r['delta']) for r in c]))


def utilization(data):
    source = {(r['case'],r['pct'],r['policy']):r for r in data if r['scenario']=='base'}
    for keys, block in partitions(data, ('scenario','policy','pct')):
        for field, value, subset in groups(block):
            common = []
            for r in subset:
                x = source[r['case'],r['pct'],r['policy']]
                if x['status']==r['status']=='FEASIBLE':
                    common.append((x,r))
            changed = sum(differences(x['assignment'],r['assignment']) for x,r in common)
            orders = sum(int(r['orders']) for _,r in common)
            total = sum(float(x['objective']) for x,_ in common)
            diff = [float(r['objective'])-float(x['objective']) for x,r in common]
            yield dict(**keys, group=field, value=value,n=len(subset),common=len(common),orders_total=orders,
                       cost_change_pct=100*sum(diff)/total if total else None,
                       mean_cost_change=fmean(diff) if diff else None,
                       changed_from_base=changed,changed_pct=100*changed/orders if orders else None,
                       **{k:sum(int(r[k]) for _,r in common) for k in ('e1_trips','colocated_trips',
                                                          'only_colocated','colocated_orders','moved_site_orders')})


def adjacent(data):
    for tags, block in partitions(data, ('scenario','case','orders','hub','policy')):
        ordered = sorted(block,key=lambda x:-int(x['pct']))
        require(tuple(int(r['pct']) for r in ordered)==tuple(percentages(tags['scenario'])),tags)
        for x,y in zip(ordered,ordered[1:]):
            yield dict(**tags,loose=x['pct'],tight=y['pct'],**compared(x,y))


def prices(data,paper):
    index = {(r['case'],r['scenario'],r['policy']):r for r in paper}
    for r in data:
        name, level = r['policy'],r['scenario']
        if name=='sequential' or level=='repeat':
            continue
        paper_level = 'base' if level in WASHES else level
        other = index[r['case'],paper_level,'M1' if name=='fixed' else 'M2']
        require(r['profile']==other['profile'] and r['e1_rate']==other['e1_rate'] and
                r['e2_rate']==other['e2_rate'],r['key'])
        yield dict(**priced_pair(r,other,float(other['transport_lb'])),paper_key=other['key'])


def tables(folder):
    data = rows(folder/'audit/runs.csv')
    paper = rows(folder/'audit/paper.csv')
    require(len(data)==990 and len(paper)==150 and all(int(r['seed'])==SEED for r in data+paper)
            and sha(folder/'plan.json')==read(folder/'audit/checks.json')['plan_sha256'], 'Incomplete audit')
    pairs = list(paired(data))
    changes = list(adjacent(data))
    price = list(prices(data,paper))
    require(len(pairs)==660 and len(changes)==585 and len(price)==600,'Unexpected panels')
    counts = dict(pairs=len(pairs),primary=Counter(r['result'] for r in pairs if r['reference']=='sequential'
                  and r['scenario']!='repeat'),adjacent=Counter(r['result'] for r in changes),
                  paper=Counter(r['result'] for r in price),certified=sum(r['certified'] for r in price))
    return {'checks.json':json_bytes(counts),'pairs.csv':csv(pairs),
            'summary.csv':csv(list(aggregate(pairs,('scenario','pct','reference')))),
            'matched.csv':csv(list(matched(pairs))),'operations.csv':csv(list(operations(data))),
            'sites.csv':csv(list(utilization(data))),'adjacent.csv':csv(changes),
            'economics.csv':csv(price),'paper_summary.csv':csv(list(report(price))),
            'stock.csv':csv(list(stock_intervals(price)))}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    files = tables(args.folder)
    output_files(args.folder/'results',files,args.check)
    print(files['checks.json'].decode())
