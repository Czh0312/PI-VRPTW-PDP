"""Reproduce the Jakarta nested samples and the Chinese reference-cost profile."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from models.common.data_loader import CUSTOMER_ORDER_COLUMNS
from tools.configuration.loader import PROJECT_ROOT


ROOT = PROJECT_ROOT / 'data' / 'jakarta'
NODE_FIELDS = ('node_id', 'node_type', 'x', 'y', *CUSTOMER_ORDER_COLUMNS)


def csv_bytes(rows, fields=None):
    buffer = io.StringIO(newline='')
    writer = csv.DictWriter(buffer, fieldnames=fields or list(rows[0]), lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode('utf-8')


def checked_bytes(path, expected):
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError(f'Source SHA-256 mismatch: {path}')
    return data


def economic_profile(evidence):
    sources, a = evidence['sources'], evidence['assumptions']
    wage, fuel, pack = sources['wages'], sources['petrol'], sources['packaging']
    days = a['operating_days_per_year']
    annual_minutes = days * a['paid_hours_per_day'] * 60
    depreciation = (1 - a['vehicle_residual_fraction']) / (days * a['vehicle_life_years'])
    rates = dict(
        distance_scale_to_km=1,
        single_use_package_price=pack['paper_cap_cny'],
        single_use_disposal_cost_per_package=0,
        container_price=pack['reusable_cap_cny'],
        container_lifetime_uses=a['container_lifetime_uses'],
        container_pool_cost_per_period=pack['reusable_cap_cny'] * sources['finance']['one_year_rate'] / days,
        cleaning_cost_per_return=(wage['packing_worker_cny_per_year'] / annual_minutes
                                  * a['active_cleaning_minutes_per_return'] + a['wash_consumables_cny_per_return']),
        tracking_cost_per_use=0,
    )
    for layer, vehicle, job in [('e1', 'van', 'driver'), ('e2', 'motorbike', 'courier')]:
        rates[layer + '_distance_cost_per_km'] = (
            fuel['cny_per_litre'] * sources[vehicle]['litres_per_100km'] / 100 + a[layer + '_maintenance_cny_per_km'])
        rates[layer + '_work_cost_per_minute'] = wage[job + '_cny_per_year'] / annual_minutes
        rates[layer + '_vehicle_cost_per_cycle'] = sources[vehicle]['list_price_cny'] * depreciation
        rates[layer + '_trip_cost'] = 0
    if set(rates) != set(evidence['rate_notes']):
        raise ValueError('Every economic coefficient must have a matching provenance entry')
    return dict(
        cost_basis='disjoint_distance_time_fixed', currency='CNY', source_type='public_proxy_scenario',
        description='雅加达两级配送，杭州人工和国内车型、油价与包材价格参照。',
        price_basis='主要运价参照2025年2月浙江油价和杭州2023年工资调查。包材取2025年上海邮政最高单项投标限价。详见不同日期的名义价格登记。',
        evaluation_period='one operating day', work_time_basis='occupied_route_minutes',
        pool_cost_basis='owned_capital_charge', evidence_file='data/jakarta/economic_sources.json',
        **{key: round(value, 9) for key, value in rates.items()},
    )


def node_row(raw, depot, node_id, kind):
    # Relative km retain every integer metre in the authors' projected coordinates.
    return dict(node_id=node_id, node_type=kind,
                x=f"{(int(raw['X']) - int(depot['X'])) / 1000:.3f}",
                y=f"{(int(raw['Y']) - int(depot['Y'])) / 1000:.3f}",
                service_time=int(raw['Service Time ']))


def next_stratum(populations, selected, next_rank):
    """At each prefix choose the most underrepresented stratum, with stable ties."""
    total = sum(populations.values())
    available = (key for key, count in populations.items() if selected[key] < count)
    return min(available, key=lambda key: (selected[key] * total - next_rank * populations[key], key))


def sample_orders(raw_rows, depot, sites, hub, filename, design):
    sampling, scenario = design['sampling'], design['order_scenario']
    strata = defaultdict(lambda: defaultdict(list))
    for line, raw in enumerate(raw_rows, 2):
        if raw['Type'] != '2':
            continue
        x, y = int(raw['X']), int(raw['Y'])
        site = min(sites, key=lambda key: ((x - sites[key][0])**2 + (y - sites[key][1])**2, key))
        ready = int(raw['Early']) + scenario['source_clock_zero_minutes_after_midnight']
        due = int(raw['Latest']) + scenario['source_clock_zero_minutes_after_midnight']
        band = 1 + bisect_right(sampling['local_band_starts_minutes'], ready)
        row = node_row(raw, depot, f'C_{hub}_{line:04d}', 'c')
        use_delay = row['service_time'] + scenario['min_use_time']
        row.update(container_count=1, goods_weight=int(raw['Demand']), release_time=scenario['release_time'],
                   delivery_ready=ready, delivery_due=due, pickup_ready=ready + use_delay,
                   pickup_due=due + use_delay + scenario['pickup_grace_after_latest_use_minutes'],
                   min_use_time=scenario['min_use_time'])
        order_key = sha256(f"{sampling['seed']}|{filename}|{line}".encode('ascii')).digest()
        strata[band][site].append((order_key, line, row))

    site_sizes = {}
    for band, buckets in strata.items():
        site_sizes[band] = {site: len(rows) for site, rows in buckets.items()}
        for rows in buckets.values():
            rows.sort(key=lambda item: (item[0], item[1]))
    band_sizes = {band: sum(counts.values()) for band, counts in site_sizes.items()}
    band_counts, site_counts = Counter(), defaultdict(Counter)
    orders, lineage = [], []
    for rank in range(1, max(sampling['sizes'].values()) + 1):
        band = next_stratum(band_sizes, band_counts, rank)
        site = next_stratum(site_sizes[band], site_counts[band], band_counts[band] + 1)
        _, line, row = strata[band][site][site_counts[band][site]]
        orders.append(row)
        lineage.append(dict(hub=hub, sample_rank=rank, source_file=filename, source_line=line,
                            node_id=row['node_id'], time_band=band, nearest_satellite=site))
        band_counts[band] += 1
        site_counts[band][site] += 1
    return orders, lineage


def derived_files():
    design = json.loads((ROOT / 'design.json').read_text(encoding='utf-8'))
    source = json.loads((ROOT / 'raw/sources.json').read_text(encoding='utf-8'))
    evidence = json.loads((ROOT / 'economic_sources.json').read_text(encoding='utf-8'))
    checked_bytes(ROOT / 'raw/LICENSE', source['license_sha256'])
    outputs, index, provenance = {}, [], []
    for filename, info in source['files'].items():
        data = checked_bytes(ROOT / 'raw' / filename, info['sha256'])
        rows = list(csv.DictReader(io.StringIO(data.decode('utf-8-sig'), newline='')))
        counts = Counter(r['Type'] for r in rows)
        if counts != {'0': 1, '1': info['satellites'], '2': info['deliveries'], '3': info['parcel_pickups']}:
            raise ValueError(f'Unexpected source node counts in {filename}')
        depot = next(r for r in rows if r['Type'] == '0')
        facilities = [node_row(depot, depot, 'D0', 'd')]
        sites = {}
        for number, raw in enumerate((r for r in rows if r['Type'] == '1'), 1):
            site = f'S{number:02d}'
            sites[site] = (int(raw['X']), int(raw['Y']))
            facilities.append(node_row(raw, depot, site, 's'))
        hub = info['hub']
        orders, lineage = sample_orders(rows, depot, sites, hub, filename, design)
        provenance.extend(lineage)
        for size, count in design['sampling']['sizes'].items():
            case_id = f'{hub}_{count:03d}'
            path = Path(size) / f'{case_id}.csv'
            sample = orders[:count]
            outputs[path] = csv_bytes(facilities + sample, NODE_FIELDS)
            bands = Counter(r['time_band'] for r in lineage[:count])
            index.append(dict(base_case_id=case_id, size=size, customer_count=count, file=path.as_posix(),
                              hub=hub, source_delivery_count=info['deliveries'], satellites=len(sites),
                              active_nearest_satellites=len({r['nearest_satellite'] for r in lineage[:count]}),
                              distinct_delivery_xy=len({(r['x'], r['y']) for r in sample}),
                              goods_kg=sum(r['goods_weight'] for r in sample),
                              orders_band_1=bands[1], orders_band_2=bands[2], orders_band_3=bands[3]))
    outputs[Path('case_index.csv')] = csv_bytes(index)
    outputs[Path('sample_lineage.csv')] = csv_bytes(provenance)
    outputs[Path('economic.json')] = (json.dumps(economic_profile(evidence), ensure_ascii=False,
                                                  allow_nan=False, indent=2) + '\n').encode('utf-8')
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Verify that the released files reproduce byte for byte')
    args = parser.parse_args()
    outputs = derived_files()
    changed = {p: data for p, data in outputs.items() if not (ROOT / p).is_file() or (ROOT / p).read_bytes() != data}
    if args.check and changed:
        parser.exit(1, f'Files differ from reconstructed release: {", ".join(map(str, changed))}\n')
    if changed:
        with TemporaryDirectory(dir=ROOT) as temp:
            for p, data in changed.items():
                stage = Path(temp) / p
                stage.parent.mkdir(parents=True, exist_ok=True)
                stage.write_bytes(data)
            for p in changed:
                (ROOT / p).parent.mkdir(parents=True, exist_ok=True)
                (Path(temp) / p).replace(ROOT / p)
    print(f'Verified {len(outputs)} derived files' if args.check else f'Updated {len(changed)} derived files')


if __name__ == '__main__':
    main()
