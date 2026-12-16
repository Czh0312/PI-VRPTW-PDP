"""Verify the released Jakarta samples against the authors' rows and the public model loaders."""
from collections import Counter
import csv

import pytest

from models.common.cycle import load_instance
from models.common.data_loader import CUSTOMER_ORDER_COLUMNS
from models.common.no_batch import load_instance as load_no_batch
from tools.configuration.loader import BENCHMARK_ROOT, load_routing_case
from tools.data.build_jakarta import ROOT, derived_files


def read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as source:
        return list(csv.DictReader(source))


def test_published_files_reproduce_from_pinned_sources():
    for relative, data in derived_files().items():
        assert (ROOT / relative).read_bytes() == data, relative


def test_nested_order_rows_match_original_deliveries_and_facilities():
    lineage = read_csv(ROOT / 'sample_lineage.csv')
    index = read_csv(ROOT / 'case_index.csv')
    assert len({(r['source_file'], r['source_line']) for r in lineage}) == len(lineage) == 250
    assert Counter(r['size'] for r in index) == {'small': 5, 'medium': 5, 'large': 5}
    assert sum(int(r['customer_count']) for r in index) == 385
    for hub in sorted({r['hub'] for r in lineage}):
        selected = [r for r in lineage if r['hub'] == hub]
        source = read_csv(ROOT / 'raw' / selected[0]['source_file'])
        raw_facilities = [r for r in source if r['Type'] in ('0', '1')]
        depot = raw_facilities[0]
        assert [int(r['sample_rank']) for r in selected] == list(range(1, 51))
        for case in (r for r in index if r['hub'] == hub):
            rows = read_csv(ROOT / case['file'])
            assert tuple(rows[0]) == ('node_id', 'node_type', 'x', 'y', *CUSTOMER_ORDER_COLUMNS)
            facilities = [r for r in rows if r['node_type'] != 'c']
            orders = [r for r in rows if r['node_type'] == 'c']
            assert len(facilities) == len(raw_facilities) == 1 + int(case['satellites'])
            for position, (r, original) in enumerate(zip(facilities, raw_facilities)):
                assert r['node_id'] == ('D0' if position == 0 else f'S{position:02d}')
                assert r['node_type'] == {'0': 'd', '1': 's'}[original['Type']]
                assert int(r['service_time']) == int(original['Service Time '])
                for axis in ('X', 'Y'):
                    assert round(float(r[axis.lower()]) * 1000) == int(original[axis]) - int(depot[axis])
            count = int(case['customer_count'])
            assert [r['node_id'] for r in orders] == [r['node_id'] for r in selected[:count]]
            for order, ref in zip(orders, selected):
                raw = source[int(ref['source_line']) - 2]
                assert raw['Type'] == '2'
                assert int(order['goods_weight']) == int(raw['Demand'])
                assert int(order['service_time']) == int(raw['Service Time ']) == 5
                assert int(order['container_count']) == 1 and int(order['release_time']) == 420
                assert int(order['min_use_time']) == 60
                assert int(order['delivery_ready']) == 420 + int(raw['Early'])
                assert int(order['delivery_due']) == 420 + int(raw['Latest'])
                assert int(order['pickup_ready']) == int(order['delivery_ready']) + 65
                assert int(order['pickup_due']) == int(order['delivery_due']) + 95
                for axis in ('X', 'Y'):
                    assert round(float(order[axis.lower()]) * 1000) == int(raw[axis]) - int(depot[axis])


@pytest.mark.parametrize('number', range(1, 7))
def test_dataset_calendar_and_monetary_rates_through_public_entry(number):
    load = load_no_batch if number == 6 else load_instance
    config, fleet = load_routing_case(ROOT / 'small/CS1_007.csv', model=number)
    problem = load(config, fleet)
    policy = problem.operating_policy
    assert (policy.minutes(policy.cycle_start), policy.minutes(policy.cycle_end)) == (420, 1860)
    assert max(policy.minutes(o.delivery_window[1]) for o in problem.orders) == 1320
    assert problem.cost_profile.config['currency'] == 'CNY'
    assert problem.cost_profile.rates['single_use_package_price'] == 3.1
    assert problem.cost_profile.rates['container_price'] == 14
    assert config['economic_config'] == str(ROOT / 'economic_single_period.json')
    bill = problem.cost_profile
    assert not bill.charges_work
    assert bill.wear_cost_per_use == 0
    assert bill.rates['container_pool_cost_per_period'] == pytest.approx(.28)
    assert bill.rates['cleaning_cost_per_return'] == pytest.approx(.10)
    for level in ('e1', 'e2'):
        assert bill.rates[level + '_vehicle_cost_per_cycle'] == 0
        assert bill.rates[level + '_work_cost_per_minute'] == 0
    legacy = load({**config, 'economic_config': str(ROOT / 'economic.json')}, fleet)
    assert legacy.cost_profile.charges_work
    assert legacy.cost_profile.wear_cost_per_use == pytest.approx(0.28)
    assert legacy.cost_profile.evidence_hash
    if number == 6:
        fixed = load({**config, 'no_work_window': False}, fleet).operating_policy
        assert (fixed.minutes(fixed.cycle_start), fixed.minutes(fixed.cycle_end)) == (420, 1860)
    if number == 1:
        base = load(*load_routing_case(BENCHMARK_ROOT / 'small/S01.csv', model=1)).operating_policy
        assert (base.minutes(base.cycle_start), base.minutes(base.cycle_end)) == (480, 1260)


def test_explicit_experiment_profile_precedes_jakarta_default(tmp_path):
    import json
    settings = tmp_path / 'legacy.json'
    settings.write_text(json.dumps(dict(benchmark_case='data/jakarta/small/CS1_007.csv',
                                        economic_config='data/jakarta/economic.json')))
    for model in range(1, 7):
        cfg, fleet = load_routing_case(settings, model=model, use_pool_config=False)
        assert cfg['economic_config'] == 'data/jakarta/economic.json'
        load = load_no_batch if model == 6 else load_instance
        assert load(cfg, fleet).cost_profile.charges_work


def test_jakarta_benchmark_and_frozen_prices(tmp_path):
    from tools.audit.audit_current_benchmark import audit
    from tools.data.benchmark_bundle import freeze_dataset
    assert audit(ROOT) == dict(base_cases=15, model_cases=90, case_tables=15)
    dataset = freeze_dataset(tmp_path, ROOT, [ROOT / 'small/CS1_007.csv'])
    assert (tmp_path / dataset / 'economic_single_period.json').read_bytes() == (
        ROOT / 'economic_single_period.json').read_bytes()


def test_legacy_schedule_diagnostic_preserves_strict_replay():
    from tools.audit.audit_jakarta_routes import replay
    errors = {}
    assert len(replay(failures=errors)) == 77
    assert len(errors) == 13 and all(key.endswith('/M6.json') for key in errors)
    assert {code for failed in errors.values() for code in failed} == {
        'E1_INCOMPLETE_COLLECTION', 'E1_PHASE_VIOLATION'}
    with pytest.raises(ValueError, match='Failed replay'):
        replay()
