"""Replay the phase-six plans and their references without rerunning ALNS."""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import mean
from zipfile import ZipFile

from models.common.no_batch.audit import audit_solution
from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact.free_bounds import bound_info, site_floors
from tools.data.build_current_benchmark import digest, read, write
from .common import BOX, EPS, WASH
from .phase5 import no_reissue_ledger
from .phase6 import (CAPS, ITERATIONS, LEVELS, POLICIES, REFERENCE, SECONDS, SEEDS, SIZES,
                     caps, jobs, metadata, paths, scenario, settings, variant)
from .verify_phase5 import check_result, load_block, verified_run


def check_block(item, path, p, seed, level):
    expected = metadata(path, p, seed, level)
    if (any(item[k] != v for k, v in expected.items())
            or set(item['runs']) != set(map(str, caps(p.total, level)))):
        raise ValueError(f'Wrong inputs for {path.stem}/{seed}/{level}')
    first = item['first']
    q = p.with_options(pool_max=p.total, objective='transport')
    r = first['result']
    check_result(q, r, seed, ITERATIONS//2)
    if (not r['feasible'] or first['no_reissue'] != no_reissue_ledger(q, r)
            or not r['info']['runtime'] <= first['wall'] < SECONDS or not 0 < first['cpu'] <= first['wall']+.01):
        raise ValueError('Invalid first stage')
    if any(set(group) != set(POLICIES) for group in item['runs'].values()):
        raise ValueError('Missing or unexpected policy')


def signature(p, r):
    return '|'.join(r['assignment'][o.customer] for o in p.orders)


def point(name, p, pct, level, seed, source, item, floor):
    group = item['runs'][str(pct)]
    first = item['first']
    initial = first['result']['info']
    k1, k2 = p.distance_cost['e1'], p.distance_cost['e2']
    if initial['objective']+EPS < floor['transport']:
        raise ValueError('First-stage cost below the transport relaxation')
    row = dict(case=name, size=p.total, seed=seed, level=level, cap_pct=pct, cap=p.pool_max, source=source,
               wash_min=p.operating_policy.cleaning_duration/60, e1_rate=k1, e2_rate=k2, ratio=k1/k2,
               candidates=len(p.satellites), colocated=any(p.distance(p.depot, s)==0 for s in p.satellites),
               first_wall=first['wall'], first_supply=initial['supply_evaluations'],
               first_transport=initial['objective'], lower=floor['total_cost'])
    results = {}
    for m in POLICIES:
        entry = group[m]
        r = verified_run(p, m, entry, seed, first if m == 'sequential' else None)
        results[m] = r
        i = r['info']
        c = r.get('cost_components', {})
        feasible = r['feasible']
        if feasible and i['objective']+EPS < floor['total_cost']:
            raise ValueError(f'Plan below relaxation: {name}/{level}/{seed}/{pct}')
        row.update({m: i.get('objective'), m+'_status': i['status'], m+'_wall': entry['wall'], m+'_cpu': entry['cpu'],
                    m+'_e1': c.get('e1_distance'), m+'_e2': c.get('e2_distance'),
                    m+'_pool': r.get('container_pool_size'), m+'_trips': len(r['e1_trips']) if feasible else None,
                    m+'_sites': len(set(r['assignment'].values())) if feasible else None,
                    m+'_colocated': sum(p.distance(p.depot, v) == 0 for v in r['assignment'].values())
                    if feasible else None,
                    m+'_map': signature(p, r) if r.get('assignment') else None})
    a, b = (results[k] for k in POLICIES)
    gain = moves = None
    if a['feasible'] and b['feasible']:
        gain = row['sequential']-row['joint']
        moves = sum(a['assignment'][c] != v for c, v in b['assignment'].items())
        transport = row['sequential_e1']+row['sequential_e2']-row['joint_e1']-row['joint_e2']
        if abs(gain-transport-BOX*(row['sequential_pool']-row['joint_pool'])) > EPS:
            raise ValueError('Inconsistent cost components')
    row.update(saving=gain, saving_pct=100*gain/row['sequential'] if gain is not None else None, moved=moves)
    return row, results


def physical_plan(r):
    # A different wash duration can change the stock requirement in either
    # direction. Do not carry an old claimed stock or price into a replay.
    return {k: r[k] for k in ('model', 'policy_version', 'assignment', 'e1_trips', 'e2_trips')}


def reprice(p, plan):
    if not set(plan['assignment'].values()).issubset(p.satellites):
        return None
    a = audit_solution(p, plan)
    if not a['valid'] or not a['periodic_replay']['valid']:
        if any(e['code'] != 'TERMINAL_DIRTY' for e in a['errors']):
            raise ValueError(a['errors'])
        return None
    return dict(mapping=signature(p, plan), pool=a['minimum_pool_for_schedule'],
                km1=a['distances']['e1'], km2=a['distances']['e2'], cost=a['objective'])


def catalog_point(p, name, level, pct, candidates):
    """A common finite timetable set, priced again with transport-first ties."""
    k1, k2 = p.distance_cost['e1'], p.distance_cost['e2']
    def transport(x):
        return x['km1']*k1+x['km2']*k2
    def cost(x):
        return transport(x) + x['pool']*BOX + p.total*WASH
    minimum = min(map(transport, candidates), default=None)
    selected = {v['mapping'] for v in candidates if transport(v) <= minimum+EPS}
    feasible = [x for x in candidates if x['pool'] <= p.pool_max]
    sequential = min((x for x in feasible if x['mapping'] in selected), key=cost, default=None)
    joint = min(feasible, key=cost, default=None)
    return dict(case=name, size=p.total, level=level, cap_pct=pct, cap=p.pool_max,
                timetables=len(candidates), admissible=len(feasible), transport=minimum, first_maps=len(selected),
                sequential=cost(sequential) if sequential else None, joint=cost(joint) if joint else None,
                saving_pct=100*(1-cost(joint)/cost(sequential)) if sequential else None)


def replay_case(path, parent, z, repeat=None, seeds=SEEDS):
    base = scenario(path)
    archived = {s: load_block(parent, path, base, s) for s in seeds}
    rows, catalog, plans, references, contexts = [], [], {}, {}, []
    levels = (*LEVELS, 'repeat') if repeat else LEVELS
    for level in levels:
        case = variant(base, level)
        items = {}
        for seed in seeds:
            key = f'{path.stem}_{seed}.json'
            item = json.loads(repeat.read(key) if level == 'repeat' else z.read(f'{level}/{key}'))
            check_block(item, path, case, seed, level)
            if level == 'stock' and archived[seed]['first'] != item['first']:
                raise ValueError('Different first-stage assignment or budget across stock limits')
            items[seed] = item
        targets = (*CAPS, *caps(base.total, level)) if level == 'stock' else caps(base.total, level)
        for pct in sorted(targets, reverse=True):
            p = case.with_options(pool_max=(case.total*pct+99)//100)
            floor = bound_info(p, site_floors(p, physical_bounds(p)))
            historical = level == 'stock' and pct in CAPS
            source = 'phase5' if historical else 'repeat' if level == 'repeat' else 'phase6'
            for seed in seeds:
                block = archived[seed] if historical else items[seed]
                row, results = point(path.stem, p, pct, level, seed, source, block, floor)
                rows.append(row)
                if level == 'stock' and pct == 60:
                    references[seed] = results
                if level != 'repeat':
                    for r in [*results.values(), block['first']['result']]:
                        if r['feasible']:
                            plan = physical_plan(r)
                            plans[json.dumps(plan, sort_keys=True)] = plan
                for m in POLICIES:
                    row[m+'_frozen_cost'] = row[m+'_frozen_pool'] = None
                    if level not in ('stock', 'away', 'repeat') and references[seed][m]['feasible']:
                        value = reprice(case, physical_plan(references[seed][m]))
                        if value:
                            row[m+'_frozen_pool'] = value['pool']
                            if value['pool'] <= p.pool_max:
                                row[m+'_frozen_cost'] = value['cost']
            if level != 'repeat':
                contexts.append((p, level, pct))
    cache = {}
    for p, level, pct in contexts:
        # Only the eligibility and wash clock affect physical replay. Rates
        # and caps are applied after re-evaluating the physical inventory.
        key = tuple(p.satellites), p.operating_policy.cleaning_duration
        if key not in cache:
            relaxed = p.with_options(pool_max=p.total)
            cache[key] = [v for plan in plans.values() if (v := reprice(relaxed, plan))]
        item = catalog_point(p, path.stem, level, pct, cache[key])
        for r in rows:
            if r['level'] == level and r['cap_pct'] == pct:
                for m in POLICIES:
                    if r[m] is not None and (item['joint'] is None or item['joint'] > r[m]+EPS):
                        raise ValueError('Common timetable set lost an audited plan')
        catalog.append(item)
    return rows, catalog


def verify(folder):
    from .phase6_analysis import tables
    config = read(folder/'settings.json')
    if config != dict(settings(), workers=config['workers']):
        raise ValueError('Invalid sensitivity settings')
    hashes = {name: digest(folder/name) for name in ('settings.json', 'solutions.zip', 'repeat.zip')}
    if (folder/'checks.json').exists() and read(folder/'checks.json')['sha256'] != hashes:
        raise ValueError('Records changed after verification')
    rows, catalog = [], []
    files = [path for n in SIZES for path in paths(n)]
    with ZipFile(REFERENCE/'solutions.zip') as parent, ZipFile(folder/'solutions.zip') as z, ZipFile(folder/'repeat.zip') as rep:
        expected = sorted(f'{path.stem}_{s}.json' for path in files for s in SEEDS)
        if len(files) != 15 or sorted(z.namelist()) != sorted(k for k, _ in jobs()) or sorted(rep.namelist()) != expected:
            raise ValueError('Incomplete or duplicate plan archive')
        for path in files:
            raw, pool = replay_case(path, parent, z, rep)
            rows.extend(raw)
            catalog.extend(pool)
            print(path.stem, len(raw), 'comparisons', len(pool), 'catalog checks', flush=True)
    tables(folder, rows, catalog)
    status = Counter(r[m+'_status'] for r in rows for m in POLICIES)
    times = {m: [r[m+'_wall'] for r in rows] for m in POLICIES}
    report = dict(sha256=hashes, pairs=Counter(r['source'] for r in rows), statuses=status,
                  first_stages=len(files)*len(SEEDS)*(len(LEVELS)+1),
                  full_catalog_cells=len(catalog), tolerance=EPS,
                  mean_wall={m:mean(v) for m,v in times.items()}, max_wall={m:max(v) for m,v in times.items()},
                  over_100ms={m:sum(t > SECONDS+.1 for t in v) for m,v in times.items()})
    write(folder/'checks.json', report)
    print(report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    verify(parser.parse_args().folder)
