"""Economics at equal warehouse rights, and witness-based minimum stock intervals."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from tools.data.build_jakarta_v2 import rows, json_bytes
from .common import EPS, BOX, WASH
from .phase8_cap_prices import priced_pair, report
from .strict_analysis import BASE, OLD_PRICES, network_effect, read_blocks
from .verify_strict import BLOCKS, csv, output_files, read, require, sha

RIGHTS = {'fixed':'M1', 'joint':'M2'}


def price_panel(runs, controls, floors):
    papers = {(r['case'],r['scenario'],r['policy']):r for r in controls if r['policy'] in RIGHTS.values()}
    for r in runs:
        case, level, name = r['case'], r['scenario'], r['policy']
        if name not in RIGHTS:
            continue
        # M1 and M2 use no pickups and no cleaning. Keep identical forward orders and rates.
        source = 'strict' if level in ('use','wash0','wash30','wash60') else level
        if (case,source,name) not in floors:
            require(level in ('waves','medium','tight','stress'), r['key'])
            continue
        x = papers[case,source,RIGHTS[name]]
        require(r['e1_rate']==x['e1_rate'] and r['e2_rate']==x['e2_rate'], r['key'])
        entry = priced_pair(r, x, floors[case,source,name])
        yield dict(**entry, source=source, paper_key=x['key'], cycle_key=r['key'])


def stock_ranges(folder, runs, controls, floors, blocks, supplement):
    """Use schedules meeting each feasible set. This is separate from policy scores."""
    certificates = {(r['case'],r['policy']):r for r in rows(folder/'intervals/stock.csv')}
    require(len(certificates)==210, 'Missing integer certificates')
    observed = defaultdict(list)
    proofs = defaultdict(dict)
    for r in read_blocks(folder,'bounds','curves.csv',blocks):
        if r['scenario']=='strict' and r['policy'] in RIGHTS:
            proofs[r['case'],r['policy']][int(r['n'])] = float(r['cost_lb'])
    for r in runs+supplement:
        if r['scenario']!='strict' or r['status']!='FEASIBLE':
            continue
        require(int(r['final_replay'])==1, r['key'])
        observed[r['case'],'joint'].append(r)
        if r['policy']=='fixed' or int(r['changed_nearest'])==0:
            observed[r['case'],'fixed'].append(r)
    for x in controls:
        if x['scenario']!='strict' or x['policy'] not in RIGHTS.values():
            continue
        name = 'fixed' if x['policy']=='M1' else 'joint'
        case = x['case']
        b = int(x['boxes'])
        floor = floors[case,'strict',name]
        known = proofs[case,name]
        require(known and int(max(known))==b, case)
        certificate = certificates[case,name]
        initial = min(known)
        minimum = max(initial,int(certificate['energy_lb']),int(certificate['count_lb']))
        known = {n:y for n,y in known.items() if n>=minimum}
        require(known, case)
        # For any n boxes the transport must dominate a forward-only relaxation.
        lower = {n:max(cost, floor+BOX*n+WASH*b) for n,cost in known.items()}
        paper_best = float(x['objective']) if x['status']=='FEASIBLE' else None
        paper_lb = floor+3.10*b
        if paper_best is not None:
            require(paper_best+EPS >= paper_lb, case)
        economic_lb = min((n for n,cost in lower.items()
                           if paper_best is None or cost < paper_best+EPS), default=None)
        candidates = observed[case,name]
        for r in candidates:
            require(int(r['pool']) in lower and lower[int(r['pool'])] <= float(r['objective'])+EPS, r['key'])
        def witness(rows):
            return min(rows, key=lambda r:(int(r['pool']),float(r['objective']),r['key']), default={})
        feasible = witness(candidates)
        best = witness(r for r in candidates if paper_best is not None and float(r['objective'])<paper_best-EPS)
        certified = witness(r for r in candidates if float(r['objective'])<paper_lb-EPS)
        upper = int(feasible['pool']) if feasible else None
        econ = int(certified['pool']) if certified else None
        if econ is not None:
            require(min(known)<=upper<=econ and economic_lb<=econ, case)
        yield dict(case=case, hub=x['hub'], orders=x['orders'], boxes=b, policy=name, paper=x['policy'],
                   initial_lb=initial, pool_lb=minimum, feasible_ub=upper, feasible_witness=feasible.get('key'),
                   observed_economic_stock=best.get('pool'), observed_witness=best.get('key'),
                   economic_lb=economic_lb, economic_ub=econ, economic_witness=certified.get('key'),
                   no_economic_stock_proven=economic_lb is None,
                   feasible_closed=upper==min(known), economic_closed=econ is not None and econ==economic_lb,
                   best_paper=paper_best, paper_lb=paper_lb, tested=len(candidates))


def historical(priced):
    require(sha(BASE/'prices/pairs.csv')==OLD_PRICES, 'Paper history changed')
    now = [dict(r,reference=r['policy']) for r in priced if r['scenario']=='strict']
    old = []
    for r in rows(BASE/'prices/pairs.csv'):
        if r['scenario']!='base':
            continue
        for k in ['gain','left_cost','right_cost']:
            r[k] = float(r[k]) if r[k] else None
        old.append(dict(r,reference=r['policy']))
    return list(network_effect(now, old, 'colocated_paper'))


def analyze(folder, blocks=BLOCKS, preview=False):
    if preview:
        from .strict_analysis import checked_runs
        controls = read_blocks(folder,'audit','controls.csv',blocks)
        runs = checked_runs(folder,blocks)
        supplement = []
    else:
        controls = rows(folder/'results/controls.csv')
        runs = rows(folder/'results/runs.csv')
        supplement = rows(folder/'stock/audit/runs.csv')
        require(len(supplement)==len(read(folder/'stock/plan.json')['tasks']) and
                len({r['key'] for r in supplement})==len(supplement), 'Probes missing')
    floors = {(r['case'],r['scenario'],r['policy']):float(r['transport_lb'])
              for r in read_blocks(folder,'bounds','paper.csv',blocks)}
    priced = list(price_panel(runs,controls,floors))
    stock = list(stock_ranges(folder,runs,controls,floors,blocks,supplement))
    changes = historical(priced)
    info = dict(pairs=len(priced), observable=Counter(r['result'] for r in priced),
                certified=sum(r['certified'] for r in priced), probes=len(supplement),
                ranges=len(stock), feasible_closed=sum(r['feasible_closed'] for r in stock),
                economic_closed=sum(r['economic_closed'] for r in stock),
                economic_ub=sum(r['economic_ub'] is not None for r in stock))
    if not preview:
        require(len(priced)==840+120+120+180+180 and len(stock)==210 and
                all(x['common']<=x['n'] for x in changes), info)
    return dict(pairs=priced, summary=list(report(priced)), stock=stock, network=changes), info


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--preview', action='store_true')
    args = parser.parse_args()
    selected = tuple(b for b in BLOCKS if b.startswith('base') and
                     (args.folder/'audit'/b/'checks.json').exists()) if args.preview else BLOCKS
    tables, checks = analyze(args.folder, selected, args.preview)
    if not args.preview:
        output_files(args.folder/'prices', {name+'.csv':csv(table) for name,table in tables.items()} |
                     {'checks.json':json_bytes(checks)}, args.check)
    print(checks)
