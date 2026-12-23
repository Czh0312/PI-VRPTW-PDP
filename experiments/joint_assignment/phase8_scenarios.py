"""Deterministic paired inputs on the 105 development cases. No outcome-dependent selection."""
import argparse
from copy import deepcopy
from itertools import combinations
import json
from math import ceil, dist, floor
from pathlib import Path
from tempfile import TemporaryDirectory

from models.common.cycle import load_instance as paper
from models.common.no_batch import load_instance
from tools.configuration.loader import load_routing_case
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import ROOT, json_bytes, rows, digest
from .phase8_inputs import RELEASE_SHA256, development_paths, sha

PAIRS = ROOT.with_name('jakarta_v2_pairs')
SCENARIOS = ('base', 'waves', 'use', 'medium', 'tight', 'weight', 'volume',
             'hours', 'relocate', 'mixed', 'stress')
SEED = 42
# Nominal van loads set the two intermediate stress levels, not observed fleet values.
CAPS = {'medium': (100, 32), 'tight': (45, 12), 'weight': (45, 80),
        'volume': (750, 12), 'stress': (100, 32)}
PROFILE = '280c4057c86c24cd66ca644720ee2daf0020f4463f76b8372e404e922bf404ea'


def location(r):
    return float(r['x']), float(r['y'])


def relocate(nodes):
    """Use only the facility network. No customer or validation data affect site choice."""
    sites = {r['node_id']: location(r) for r in nodes if r['node_type'] == 's'}
    depot = next(location(r) for r in nodes if r['node_type'] == 'd')
    old, = [s for s in sites if sites[s] == depot]
    other = sorted(set(sites) - {old})
    existing = [depot] + [sites[s] for s in other]
    options = []
    for a, b in combinations(other, 2):
        mid = tuple(round((x+y)/2, 3) for x, y in zip(sites[a], sites[b]))
        options.append((-min(dist(mid, x) for x in existing), a, b, mid))
    gap, a, b, point = min(options)
    if gap >= 0:
        raise ValueError('No distinct candidate midpoint')
    site = next(r for r in nodes if r['node_id'] == old)
    site.update(x=f'{point[0]:.3f}', y=f'{point[1]:.3f}')
    return dict(site=old, between=[a, b], x_km=point[0], y_km=point[1], clearance_km=round(-gap, 6))


def transform(source, scenario):
    if scenario not in SCENARIOS:
        raise ValueError(scenario)
    nodes = deepcopy(source)
    orders = [r for r in nodes if r['node_type'] == 'c']

    def rank(label):
        return sorted(orders, key=lambda r: digest(f"{SEED}|{label}|{r['node_id']}".encode()))
    if scenario in ('waves', 'stress'):
        for r in orders:
            start = int(r['delivery_ready'])
            r['release_time'] = str(420 if start < 840 else 720 if start < 1080 else 960)
    if scenario in ('use', 'stress'):
        k = len(orders)//3
        for i, r in enumerate(rank('use')):
            minutes = 30 if i < k else 90 if i >= len(orders)-k else 60
            delay = int(r['service_time']) + minutes
            r.update(min_use_time=str(minutes), pickup_ready=str(int(r['delivery_ready']) + delay),
                     pickup_due=str(int(r['delivery_due']) + delay + 30))
    if scenario in ('mixed', 'stress'):
        for r in rank('boxes')[:round(len(orders)*.2)]:
            r['container_count'] = '2'
    moved = relocate(nodes) if scenario == 'relocate' else None
    return nodes, moved


def settings(size, scenario):
    config = json.loads((ROOT / size / 'config.json').read_bytes())
    config.update(dataset_version=f'jakarta_v2_{scenario}')
    if scenario in CAPS:
        kg, boxes = CAPS[scenario]
        config['fleet'].update(E1_Qk=kg, E1_Ck=round(boxes * .03, 3))
    if scenario == 'hours':
        config['vehicle_end'] = 1440
    return config


def build(root):
    source = development_paths()
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise FileExistsError(root)
    files, index, sites = {}, [], {}

    def put(name, content):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as handle:
            handle.write(content)
        files[name] = digest(content)
    for scenario in SCENARIOS:
        put(f'{scenario}/economic.json', (ROOT / 'economic.json').read_bytes())
        for size in ('small', 'medium', 'large'):
            put(f'{scenario}/{size}/config.json', json_bytes(settings(size, scenario)))
    for path in source:
        original = rows(path)
        base = sha(path)
        for scenario in SCENARIOS:
            nodes, moved = transform(original, scenario)
            if moved:
                hub = path.stem.split('_')[0]
                if sites.setdefault(hub, moved) != moved:
                    raise ValueError('Inconsistent hub relocation')
            name = f'{scenario}/{path.parent.name}/{path.name}'
            put(name, csv_bytes(nodes))
            orders = [r for r in nodes if r['node_type'] == 'c']
            index.append(dict(case=path.stem, hub=path.stem.split('_')[0], size=path.parent.name,
                              split='development', scenario=scenario, orders=len(orders),
                              boxes=sum(int(r['container_count']) for r in orders),
                              scenario_seed=SEED, source_sha256=base, file=name, sha256=files[name]))
    put('case_index.csv', csv_bytes(index))
    put('design.json', json_bytes(dict(parent=RELEASE_SHA256, version='paired_v1', seed=SEED,
        scenarios=SCENARIOS, capacities_kg_boxes=CAPS, release_minutes=[420, 720, 960],
        use_minutes=[30, 60, 90], pickup_grace=30, wash=15, vehicle_end_minutes=1440,
        two_box_target_share=.2, relocated_sites=sites, stress=['waves', 'use', 'medium', 'mixed'])))
    (root / 'checksums.json').write_bytes(json_bytes(files))
    return len(index)


def require(value, context):
    if not value:
        raise ValueError(context)


def load(path, model=6):
    config, fleet = load_routing_case(path, model=model, use_pool_config=False)
    # Keep the operating day anchored at 07:00, even under staggered release.
    config['no_work_window'] = False
    if model == 6:
        # V1–V5 used mandatory collection. New comparisons opt in per arm.
        config['no_batch_options'] = dict(config.get('no_batch_options', {}), partial_collection=False)
    else:
        config['objective_mode'] = 'cost'
    return (load_instance if model == 6 else paper)(config, fleet)


def pressure(p):
    f = p.fleet
    kg = sum(o.goods_weight for o in p.orders) + p.total*f.container_weight
    volume = p.total*f.container_volume
    loaded_kg = ceil((kg-1e-7)/f.e1_weight_cap)
    empty_kg = ceil((p.total*f.container_weight-1e-7)/f.e1_weight_cap)
    by_volume = ceil((volume-1e-7)/f.e1_volume_cap)
    return dict(full_kg=kg, empty_kg=p.total*f.container_weight, boxes=p.total,
                cap_kg=f.e1_weight_cap, cap_boxes=floor((f.e1_volume_cap+1e-7)/f.container_volume),
                delivery_lb_kg=loaded_kg, pickup_lb_kg=empty_kg, trips_lb_volume=by_volume,
                delivery_lb=max(loaded_kg, by_volume), pickup_lb=max(empty_kg, by_volume))


def check_case(path, scenario, base, n):
    p = load(path)
    day = p.operating_policy
    f = p.fleet
    vehicle_end = 1440 if scenario == 'hours' else 1860
    require((day.cycle_start, day.cycle_end, day.vehicle_deadline, day.cleaning_duration)
            == (25200, 111600, vehicle_end*60, 900), path)
    require(p.cost_profile.hash == PROFILE and p.objective_mode == 'total_cost', path)
    require((f.e1_count, f.e2_per_sat_count, f.e2_weight_cap, f.e2_volume_cap,
             f.container_volume, f.container_weight, f.speed) == (2, 4, 160, .06, .03, 1, .35), path)
    data = pressure(p)
    require((data['cap_kg'], data['cap_boxes']) == CAPS.get(scenario, (750, 80)), path)
    require(p.satellites == base.satellites and p.order_map.keys() == base.order_map.keys()
            and len(p.orders) == n and all(p.service(s) == base.service(s) for s in p.satellites), path)
    require(p.total == n + (round(n*.2) if scenario in ('mixed', 'stress') else 0), path)
    require(sum(o.min_use_time for o in p.orders) == 3600*n, path)
    changes, conflicts = 0, []
    for o in p.orders:
        source = base.order_map[o.id]
        require((o.customer, o.goods_weight, o.delivery_window, o.service_time)
                == (source.customer, source.goods_weight, source.delivery_window, source.service_time), path)
        a, b = o.delivery_window
        release = (420 if scenario not in ('waves', 'stress') or a < 840*60
                   else 720 if a < 1080*60 else 960)
        require(o.release_time == release*60 and o.count in (1, 2), path)
        require(o.pickup_window == (a+o.service_time+o.min_use_time, b+o.service_time+o.min_use_time+1800), path)
        require(o.min_use_time in ((1800, 3600, 5400) if scenario in ('use', 'stress') else (3600,)), path)
        require(o.goods_weight+o.count <= min(f.e1_weight_cap, f.e2_weight_cap)
                and o.count*.03 <= min(f.e1_volume_cap, f.e2_volume_cap)+1e-7, path)
        s = min(p.satellites, key=lambda site: (p.distance(site, o.customer), site))
        require(o.satellite == s, path)
        changes += s != source.satellite
        earliest = (o.release_time + day.e1_load_time + p.travel(p.depot, s) + p.service(s)
                    + day.e2_dispatch_prep_time + p.travel(s, o.customer))
        if earliest > b:
            conflicts.append(o.id)
    require(scenario == 'relocate' or changes == 0, path)
    if scenario in ('base', 'mixed', 'hours'):
        for model in (1, 2):
            q = load(path, model)
            require(q.cost_profile.hash == PROFILE and q.total == p.total
                    and q.operating_policy.cycle_end == day.vehicle_deadline
                    and vars(q.fleet) == vars(p.fleet) and q.satellites == p.satellites
                    and [(o.id, o.count, o.goods_weight, o.delivery_window) for o in q.orders] ==
                        [(o.id, o.count, o.goods_weight, o.delivery_window) for o in p.orders], path)
    return dict(case=path.stem, scenario=scenario, orders=n, **data, changed_nearest=changes,
                candidates=len(p.satellites), nearest_sites=len({o.satellite for o in p.orders}),
                colocated_sites=sum(p.distance(p.depot, s)==0 for s in p.satellites),
                vehicle_end=vehicle_end, clean_end=1860, release_conflicts='|'.join(conflicts),
                cost_profile=p.cost_profile.hash)

def verify(root, output=None):
    files = json.loads((root / 'checksums.json').read_bytes())
    with TemporaryDirectory() as tmp:
        other = Path(tmp)
        count = build(other)
        require((other / 'checksums.json').read_bytes() == (root / 'checksums.json').read_bytes(), 'Manifest changed')
        expected = set(files) | {'checksums.json'}
        actual = {p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()}
        require(actual - {'README.md'} == expected, 'Missing or unexpected scenario files')
        for name, code in files.items():
            require(sha(root / name) == code and (root / name).read_bytes() == (other / name).read_bytes(), name)
    paired = {p.stem: p for p in development_paths()}
    audited = []
    for cid, original in paired.items():
        rel = original.relative_to(ROOT)
        reference = rows(original)
        baseline = load(original)
        require(sha(root / 'base' / rel) == sha(original), original)
        for scenario in SCENARIOS:
            path = root / scenario / rel
            table = rows(path)
            require(len(table) == len(reference), path)
            allowed = set()
            if scenario in ('waves', 'stress'):
                allowed.add('release_time')
            if scenario in ('use', 'stress'):
                allowed.update(('pickup_ready', 'pickup_due', 'min_use_time'))
            if scenario in ('mixed', 'stress'):
                allowed.add('container_count')
            for a, b in zip(reference, table):
                allowed_here = allowed if a['node_type'] == 'c' else set()
                if scenario == 'relocate' and a['node_type'] == 's' and location(a) == (0., 0.):
                    allowed_here = {'x', 'y'}
                require({k for k in a if a[k] != b[k]} <= allowed_here, (cid, scenario, a['node_id']))
            item = check_case(path, scenario, baseline, baseline.order_count)
            require(item['colocated_sites'] == int(scenario != 'relocate'), path)
            audited.append(item)
    require(len(audited) == count == 105*len(SCENARIOS), 'Unpaired panel')
    summary = dict(release=sha(root / 'checksums.json'), development_cases=len(paired), scenarios=len(SCENARIOS),
                   paired_inputs=len(audited), files_verified=len(files)+1, holdout_cases=0,
                   paper_inputs=2*sum(r['scenario'] in ('base', 'mixed', 'hours') for r in audited),
                   release_conflict_orders=sum(len(r['release_conflicts'].split('|')) for r in audited
                                               if r['release_conflicts']),
                   relocated_nearest_changes=sum(r['changed_nearest'] for r in audited))
    if output:
        output.mkdir(parents=True, exist_ok=False)
        (output / 'inputs.csv').write_bytes(csv_bytes(audited))
        (output / 'checks.json').write_bytes(json_bytes(summary))
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=PAIRS)
    parser.add_argument('--build', action='store_true')
    parser.add_argument('--audit', type=Path)
    args = parser.parse_args()
    if args.build:
        print('Built', build(args.root), 'paired tables', flush=True)
    print(json.dumps(verify(args.root, args.audit), indent=2))
