"""Audit v2 against raw records and model objects, independently of the sampling code."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
import json
from math import hypot
from pathlib import Path
from statistics import fmean

from experiments.joint_assignment.phase8_inputs import (
    RELEASE_SHA256, development_paths, locked_files, sha, simulated_cases,
)
from models.common.cycle import load_instance
from models.common.no_batch import load_instance as load_six
from tools.configuration.loader import load_routing_case
from tools.data import build_jakarta as v1
from tools.data.build_jakarta_v2 import ROOT, check, json_bytes, rows

SIZES = {'small': 7, 'medium': 20, 'large': 50}
HUBS = dict(CS1=1281, CS2=990, CS3=1229, CS4=817, CS5=1091)
SPLITS = ('development', 'holdout')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def raw_population():
    populations, facilities = {}, {}
    old = {(r['source_file'], int(r['source_line'])) for r in rows(v1.ROOT / 'sample_lineage.csv')}
    require(len(old) == 250, 'Invalid v1 exclusion list')
    for hub, eligible in HUBS.items():
        filename = f'CS_{hub[-1]}_D.csv'
        source = rows(v1.ROOT / 'raw' / filename)
        sites = [r for r in source if r['Type'] in ('0', '1')]
        locations = [(int(s['X']), int(s['Y'])) for s in sites]
        x0, y0 = locations[0]
        facilities[hub] = [('D0' if not i else f'S{i:02d}', 's' if i else 'd', x-x0, y-y0,
                            int(sites[i]['Service Time '])) for i, (x, y) in enumerate(locations)]
        population = {}
        for line, raw in enumerate(source, 2):
            if raw['Type'] != '2':
                continue
            x, y = int(raw['X']), int(raw['Y'])
            distance, satellite = min((hypot(x-a, y-b), i) for i, (a, b) in enumerate(locations[1:], 1))
            start, end = int(raw['Early']) + 420, int(raw['Latest']) + 420
            key = filename, line
            population[key] = dict(eligible=key not in old, x=x, y=y, dx=x-x0, dy=y-y0,
                                   window=(start, end), band=1 + (start >= 840) + (start >= 1080),
                                   site=f'S{satellite:02d}', kg=int(raw['Demand']), service=int(raw['Service Time ']),
                                   nearest_km=distance/1000, radial_km=hypot(x-x0, y-y0)/1000)
        require(len(population) == eligible + 50 and len(set(population) & old) == 50, hub)
        populations[hub] = population
    return populations, facilities, old


def node(r):
    return (r['node_id'], r['node_type'], Decimal(r['x'])*1000, Decimal(r['y'])*1000, int(r['service_time']))


def check_order(hub, ref, exported, population):
    key = ref['source_file'], int(ref['source_line'])
    raw = population.get(key)
    require(raw and raw['eligible'], f'Unknown, ineligible or v1 delivery: {key}')
    a, b = raw['window']
    service = raw['service']
    cid = f'C_{hub}_{key[1]:04d}'
    require((ref['node_id'], int(ref['time_band']), ref['nearest_satellite']) == (cid, raw['band'], raw['site'])
            and (int(ref['raw_x_m']), int(ref['raw_y_m']), int(ref['raw_early']), int(ref['raw_latest']),
                 int(ref['service_minutes']), int(ref['goods_kg'])) == (raw['x'], raw['y'], a-420, b-420, service, raw['kg'])
            and ref['selection_sha256'] == sha256(f'42|{key[0]}|{key[1]}'.encode()).hexdigest(),
            f'Invalid lineage: {key}')
    require(node(exported) == (cid, 'c', raw['dx'], raw['dy'], service)
            and tuple(int(exported[k]) for k in ('container_count', 'goods_weight', 'release_time',
                'delivery_ready', 'delivery_due', 'pickup_ready', 'pickup_due', 'min_use_time'))
            == (1, raw['kg'], 420, a, b, a+service+60, b+service+90, 60), f'Invalid order conversion: {key}')
    return key, raw


def check_models(path, expected, design, rates, profile_hash):
    for model in range(1, 7):
        cfg, fleet = load_routing_case(path, model=model, use_pool_config=False)
        context = f'{path.stem}/M{model}'
        require(cfg['dataset_version'] == 'jakarta_v2' and cfg['model'] == model and cfg['seed'] == 42
                and Path(cfg['benchmark_config']) == path.with_name('config.json')
                and Path(cfg['economic_config']) == path.parents[1] / 'economic.json'
                and cfg['routing_config'] == design['fleet']
                and all(fleet['operating_policy'][k] == v for k, v in design['operations'].items()),
                f'Wrong effective input: {context}')
        p = (load_six if model == 6 else load_instance)(cfg, fleet)
        policy, f = p.operating_policy, p.fleet
        require(p.cost_profile.config == rates and p.cost_profile.hash == profile_hash
                and not p.cost_profile.charges_work and p.cost_profile.wear_cost_per_use == 0
                and (policy.cycle_start, policy.cycle_end, policy.cleaning_duration,
                     policy.time_tick_seconds) == (25200, 111600, 900, 1)
                and (f.e1_count, f.e2_per_sat_count, f.e1_weight_cap, f.e2_weight_cap,
                     f.e1_volume_cap, f.e2_volume_cap, f.container_weight, f.container_volume,
                     f.speed) == (2, 4, 750, 160, 2.4, .06, 1, .03, .35), f'Rates or fleet: {context}')
        require(len(p.orders) == p.total == len(expected) and {o.customer for o in p.orders} == set(expected)
                and p.free_assignment == (model in (2, 4)), f'Order set or assignment mode: {context}')
        for o in p.orders:
            raw = expected[o.customer]
            a, b = raw['window']
            require(o.satellite == raw['site'] and o.count == 1 and o.goods_weight == raw['kg']
                    and o.delivery_window == (a*60, b*60)
                    and o.service_time == raw['service']*60, f'Order differs: {context}/{o.customer}')
            if model == 6:
                require(o.release_time == 25200 and o.min_use_time == 3600 and p.objective_mode == 'total_cost'
                        and o.pickup_window == ((a+raw['service']+60)*60, (b+raw['service']+90)*60),
                        f'M6 schedule input differs: {context}/{o.customer}')


def tv_pp(sample, reference, fields):
    """Total variation in percentage points on a shared categorical partition."""
    def counts(group):
        return Counter(tuple(o[k] for k in fields) for o in group)
    a, b = counts(sample), counts(reference)
    return 50 * sum(abs(a[k]/len(sample) - b[k]/len(reference)) for k in sorted(a.keys() | b.keys()))


def distributions(populations, selected):
    for hub, population in populations.items():
        for base in ('eligible', 'raw'):
            reference = [r for r in population.values() if base == 'raw' or r['eligible']]
            for size in ['all', *SIZES]:
                for split in ['all', *SPLITS]:
                    group = [r for r in selected[hub] if (size == 'all' or size == r['size'])
                             and (split == 'all' or split == r['split'])]
                    row = dict(hub=hub, reference=base, size=size, split=split,
                               reference_n=len(reference), sample_n=len(group))
                    for name, fields in [('band', ['band']), ('window', ['window']), ('weight', ['kg']),
                                         ('nearest', ['site']), ('joint', ['band', 'site'])]:
                        row[name + '_tv_pp'] = round(tv_pp(group, reference, fields), 6)
                    for name in ('kg', 'radial_km', 'nearest_km', 'dx', 'dy'):
                        avg = fmean(r[name] for r in group)
                        ref = fmean(r[name] for r in reference)
                        row['reference_' + name] = round(ref, 6)
                        row['sample_' + name] = round(avg, 6)
                        row['delta_' + name] = round(avg-ref, 6)
                    yield row


def audit(root=ROOT):
    root = root.resolve()
    files = locked_files(root)
    for name, expected in files.items():
        require(sha(root / name) == expected, f'Changed file: {name}')
    count = check(root)
    source, facilities, old = raw_population()
    index = rows(root / 'case_index.csv')
    refs, picked = defaultdict(list), defaultdict(list)
    for r in rows(root / 'sample_lineage.csv'):
        refs[r['base_case_id']].append(r)
    for split in SPLITS:
        require(rows(root / f'{split}.csv') == [r for r in index if r['split'] == split], split)
    require(len(development_paths(root)) == 105, 'Development set')
    design = json.loads((v1.ROOT / 'design.json').read_bytes())
    rates = json.loads((v1.ROOT / 'economic_single_period.json').read_bytes())
    profile = sha256(json.dumps(rates, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode()).hexdigest()
    remaining = {f'{hub}_{n:03d}_R{i:02d}' for hub in HUBS for n in SIZES.values() for i in range(1, 11)}
    require(set(refs) == remaining and len(index) == len(remaining), 'Unexpected case IDs')
    orders, same_xy_cases, model_checks = set(), 0, 0
    split_orders, split_cases = Counter(), Counter()
    diagnostics = []
    for case in index:
        cid, hub, size, i = (case[k] for k in ('base_case_id', 'hub', 'size', 'replicate'))
        n, rep = SIZES[size], int(i)
        split = 'development' if rep <= 7 else 'holdout'
        path = root / size / f'{cid}.csv'
        require(cid in remaining and cid == f'{hub}_{n:03d}_R{rep:02d}' and case['split'] == split
                and case['file'] == path.relative_to(root).as_posix() and int(case['customer_count']) == n
                and int(case['satellites']) == len(facilities[hub])-1 and case['sha256'] == sha(path),
                f'Invalid case: {cid}')
        remaining.remove(cid)
        table = rows(path)
        require([node(r) for r in table[:-n]] == facilities[hub] and len(refs[cid]) == n,
                f'Wrong facilities or order count: {cid}')
        expected = {}
        for ref, exported in zip(refs[cid], table[-n:]):
            require(all(ref[k] == case[k] for k in ('replicate', 'split', 'hub', 'size')), f'Wrong split: {cid}')
            key, item = check_order(hub, ref, exported, source[hub])
            require(key not in orders and key not in old, f'Reused source row: {key}')
            orders.add(key)
            picked[hub].append(dict(item, split=split, size=size, replicate=rep))
            expected[exported['node_id']] = item
        unique_xy = len({(o['x'], o['y']) for o in expected.values()})
        require(len(expected) == n and int(case['distinct_delivery_xy']) == unique_xy,
                f'Unexpected deduplication: {cid}')
        same_xy_cases += unique_xy < n
        split_orders[split] += n
        split_cases[split] += 1
        check_models(path, expected, design, rates, profile)
        model_checks += 6
        diagnostics.append(dict(case=cid, split=split, size=size, count=n, distinct_xy=unique_xy,
                                sha256=sha(path), config_sha256=sha(path.with_name('config.json')),
                                economic_sha256=sha(root / 'economic.json'), profile_sha256=profile, models_checked=6))
    require(not remaining and len(orders) == 3850 and split_orders == {'development': 2695, 'holdout': 1155}
            and split_cases == {'development': 105, 'holdout': 45}, 'Unexpected split counts')
    strata = []
    for hub, sample in picked.items():
        require(len(sample) == 770, hub)
        cells = Counter((r['band'], r['site']) for r in source[hub].values() if r['eligible'])
        for cell, capacity in sorted(cells.items()):
            chosen = [r for r in sample if (r['band'], r['site']) == cell]
            require(len(chosen) <= capacity, f'Sparse cell capacity: {hub}/{cell}')
            strata.append(dict(hub=hub, band=cell[0], site=cell[1], eligible=capacity, sampled=len(chosen),
                               unused=capacity-len(chosen), development=sum(r['split']=='development' for r in chosen),
                               holdout=sum(r['split']=='holdout' for r in chosen)))
        for size in SIZES:
            group = [r for r in sample if r['size'] == size]
            for key in (lambda r: r['band'], lambda r: (r['band'], r['site'])):
                reps = defaultdict(lambda: [0]*10)
                for r in group:
                    reps[key(r)][r['replicate']-1] += 1
                require(all(max(v)-min(v) <= 1 for v in reps.values()), f'Unbalanced stratum: {hub}/{size}')
    summary = dict(version='jakarta_v2', release_sha256=RELEASE_SHA256, clean_files_verified=count,
                   raw_deliveries=sum(map(len, source.values())), v1_excluded=len(old), eligible=HUBS,
                   cases=split_cases, unique_orders=split_orders, overlap_v1=len(orders & old),
                   repeated_orders=sum(map(len, picked.values()))-len(orders),
                   cases_with_colocated_deliveries=same_xy_cases, models_checked=model_checks,
                   economic_sha256=sha(root / 'economic.json'), profile_sha256=profile)
    return summary, {'loaded.csv': diagnostics, 'strata.csv': strata,
                     'distribution.csv': list(distributions(source, picked)), 'simulation.csv': simulated_cases()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', type=Path, default=ROOT)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--output', type=Path)
    group.add_argument('--check', type=Path)
    args = parser.parse_args()
    summary, tables = audit(args.dataset)
    files = {'checks.json': json_bytes(summary), **{name: v1.csv_bytes(data) for name, data in tables.items()}}
    if args.output:
        args.output.mkdir(parents=True, exist_ok=False)
        for name, content in files.items():
            (args.output / name).write_bytes(content)
    if args.check:
        for name, content in files.items():
            require((args.check / name).read_bytes() == content, f'Changed diagnostic: {name}')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
