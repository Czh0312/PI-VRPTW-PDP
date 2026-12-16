"""Build the disjoint Jakarta v2 order tables. No solver or outcome enters sampling."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
from hashlib import sha256
import json
from math import gcd
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.data import build_jakarta as v1

ROOT = v1.ROOT.with_name('jakarta_v2')
RECIPE = Path(__file__).with_name('jakarta_v2.json')
SPLITS = ('development', 'holdout')


def json_bytes(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2) + '\n').encode()


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def digest(data):
    return sha256(data).hexdigest()


def apportion(population, count):
    """Integer largest remainder. At most one rounding unit per nonempty stratum."""
    total = sum(population.values())
    if not 0 <= count <= total or any(n < 0 for n in population.values()):
        raise ValueError('Stratum capacity exceeded')
    if not count:
        return Counter()
    base = Counter({k: count * n // total for k, n in population.items()})
    priority = sorted(population, key=lambda k: (-(count * population[k] % total), k))
    base.update(priority[:count - sum(base.values())])
    return +base


def quota(population, count):
    bands = Counter()
    for (band, _), n in population.items():
        bands[band] += n
    result = Counter()
    for band, n in apportion(bands, count).items():
        cells = {key: value for key, value in population.items() if key[0] == band}
        result.update(apportion(cells, n))
    return result


def allocate(buckets, sampling):
    """Select once per hub, then split quotas by size and deal cyclically to replicates."""
    repeats = sum(len(sampling[k]) for k in SPLITS)
    stride = sampling['stride']
    if (sorted(sampling['development'] + sampling['holdout']) != list(range(1, repeats + 1))
            or gcd(stride, repeats) != 1):
        raise ValueError('Invalid split or cyclic stride')
    sizes = sampling['sizes']
    remaining = quota({k: len(v) for k, v in buckets.items()}, repeats * sum(sizes.values()))
    streams = {k: iter(sorted(v, key=lambda item: (item[0], item[1]))) for k, v in buckets.items()}
    for size, n in sorted(sizes.items(), key=lambda pair: pair[1]):
        counts = quota(remaining, n * repeats)
        remaining -= counts
        groups = [[] for _ in range(repeats)]
        position = 0
        for cell in sorted(counts):
            for _ in range(counts[cell]):
                groups[position * stride % repeats].append(next(streams[cell]))
                position += 1
        for rep, group in enumerate(groups, 1):
            if len(group) != n:
                raise ValueError('Unbalanced case size')
            split = next(s for s in SPLITS if rep in sampling[s])
            yield size, rep, split, sorted(group, key=lambda item: item[1])


def hub_rows(filename, info, design, excluded):
    raw = rows(v1.ROOT / 'raw' / filename)
    hub = info['hub']
    depot = next(r for r in raw if r['Type'] == '0')
    facilities = [v1.node_row(depot, depot, 'D0', 'd')]
    sites = {}
    for i, r in enumerate((r for r in raw if r['Type'] == '1'), 1):
        site = f'S{i:02d}'
        sites[site] = int(r['X']), int(r['Y'])
        facilities.append(v1.node_row(r, depot, site, 's'))
    s, op = design['sampling'], design['order_scenario']
    buckets = defaultdict(list)
    for line, r in enumerate(raw, 2):
        if r['Type'] != '2' or (filename, line) in excluded:
            continue
        x, y = int(r['X']), int(r['Y'])
        nearest = min(sites, key=lambda k: ((x-sites[k][0])**2 + (y-sites[k][1])**2, k))
        ready = int(r['Early']) + op['source_clock_zero_minutes_after_midnight']
        due = int(r['Latest']) + op['source_clock_zero_minutes_after_midnight']
        band = 1 + bisect_right(s['local_band_starts_minutes'], ready)
        node = v1.node_row(r, depot, f'C_{hub}_{line:04d}', 'c')
        delay = node['service_time'] + op['min_use_time']
        node.update(goods_weight=int(r['Demand']), container_count=1, release_time=op['release_time'],
                    delivery_ready=ready, delivery_due=due, min_use_time=op['min_use_time'],
                    pickup_ready=ready + delay, pickup_due=due + delay + op['pickup_grace_after_latest_use_minutes'])
        key = digest(f"{s['seed']}|{filename}|{line}".encode('ascii'))
        record = dict(source_file=filename, source_line=line, node_id=node['node_id'], time_band=band,
                      nearest_satellite=nearest, raw_x_m=x, raw_y_m=y, raw_early=r['Early'],
                      raw_latest=r['Latest'], service_minutes=node['service_time'], goods_kg=node['goods_weight'],
                      selection_sha256=key)
        buckets[band, nearest].append((key, line, node, record))
    if sum(map(len, buckets.values())) != s['available_by_hub'][hub]:
        raise ValueError(f'Unexpected eligible population for {hub}')
    return facilities, buckets


def derived_files():
    recipe = json.loads(RECIPE.read_bytes())
    inputs = {p: v1.checked_bytes(v1.ROOT / p, expected) for p, expected in recipe['inputs_sha256'].items()}
    # Reconstruct all v1 tables as well as its lineage before accepting the exclusion list.
    for path, data in v1.derived_files().items():
        v1.checked_bytes(v1.ROOT / path, digest(data))
    source = json.loads(inputs['raw/sources.json'])
    original = json.loads(inputs['design.json'])
    excluded = {(r['source_file'], int(r['source_line'])) for r in rows(v1.ROOT / 'sample_lineage.csv')}
    if len(excluded) != 250:
        raise ValueError('Expected 250 distinct v1 deliveries')
    design = {**recipe, 'source_commit': source['commit'], 'source_files': source['files'],
              'order_scenario': original['order_scenario'], 'fleet': original['fleet'],
              'operations': original['operations']}
    rates = inputs['economic_single_period.json']
    files = {'design.json': json_bytes(design), 'economic.json': rates}
    for size in design['sampling']['sizes']:
        config = dict(dataset_version=design['version'], economic_sha256=digest(rates),
                      fleet=design['fleet'], operations=design['operations'],
                      alns_time=json.loads((v1.ROOT / size / 'config.json').read_bytes())['alns_time'])
        files[f'{size}/config.json'] = json_bytes(config)
    index, lineage = [], []
    for filename, info in sorted(source['files'].items()):
        hub = info['hub']
        facilities, buckets = hub_rows(filename, info, design, excluded)
        for size, rep, split, group in allocate(buckets, design['sampling']):
            case_id = f'{hub}_{len(group):03d}_R{rep:02d}'
            path = f'{size}/{case_id}.csv'
            orders = [item[2] for item in group]
            files[path] = v1.csv_bytes(facilities + orders, v1.NODE_FIELDS)
            common = dict(base_case_id=case_id, hub=hub, size=size, replicate=rep, split=split)
            lineage.extend(dict(**common, **record) for _, _, _, record in group)
            bands = Counter(item[3]['time_band'] for item in group)
            index.append(dict(**common, customer_count=len(group), file=path, satellites=len(facilities)-1,
                              active_nearest_satellites=len({r[3]['nearest_satellite'] for r in group}),
                              distinct_delivery_xy=len({(r['x'], r['y']) for r in orders}),
                              goods_kg=sum(r['goods_weight'] for r in orders),
                              orders_band_1=bands[1], orders_band_2=bands[2], orders_band_3=bands[3],
                              sampling_seed=design['sampling']['seed'], scenario_seed=design['scenario_seed'],
                              solver_seed=design['solver_seed'], sha256=digest(files[path])))
    files['case_index.csv'] = v1.csv_bytes(index)
    files['sample_lineage.csv'] = v1.csv_bytes(lineage)
    for split in SPLITS:
        files[split + '.csv'] = v1.csv_bytes([r for r in index if r['split'] == split])
    files['checksums.json'] = json_bytes({p: digest(data) for p, data in sorted(files.items())})
    return files


def build(output):
    """Write only to an empty destination. Existing samples must never be replaced."""
    files = derived_files()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise FileExistsError(f'Expected a new or empty directory: {output}')
    for name, data in files.items():
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as stream:
            stream.write(data)
    return len(files)


def check(output):
    with TemporaryDirectory() as temp:
        clean = Path(temp) / 'jakarta_v2'
        count = build(clean)
        expected = {p.relative_to(clean) for p in clean.rglob('*') if p.is_file()}
        actual = {p.relative_to(output) for p in output.rglob('*') if p.is_file()}
        changed = expected.symmetric_difference(actual - {Path('README.md')})
        changed.update(p for p in actual & expected if (output / p).read_bytes() != (clean / p).read_bytes())
        if changed:
            raise ValueError(f'Clean reconstruction differs: {sorted(map(str, changed))[:5]}')
        return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    count = (check if args.check else build)(args.output)
    print('Verified' if args.check else 'Generated', count, 'files in', args.output)


if __name__ == '__main__':
    main()
