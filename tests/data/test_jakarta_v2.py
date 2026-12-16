"""Release, input isolation, rates and raw-row regressions for Jakarta v2."""
from collections import Counter
import shutil

import pytest

from experiments.joint_assignment.phase8_inputs import RELEASE_SHA256, development_paths, sha
from experiments.runs.run_current_benchmark import main as batch
from models.common.no_batch import load_instance
from tools.audit.audit_jakarta_v2 import audit, check_order, raw_population
from tools.configuration.loader import BENCHMARK_ROOT, load_routing_case
from tools.data import build_jakarta as v1
from tools.data.build_jakarta_v2 import ROOT, apportion, build, check, quota, rows


def test_release_rebuilt_and_independently_verified_through_all_models():
    summary, tables = audit()
    assert summary['release_sha256'] == RELEASE_SHA256
    assert summary['clean_files_verified'] == 160
    assert summary['unique_orders'] == {'development': 2695, 'holdout': 1155}
    assert summary['repeated_orders'] == summary['overlap_v1'] == 0
    assert summary['cases_with_colocated_deliveries'] == 37
    assert summary['models_checked'] == 900
    assert len(tables['distribution.csv']) == 120
    assert len(tables['strata.csv']) == 108
    assert sum(r['sampled'] for r in tables['strata.csv']) == 3850
    assert summary['economic_sha256'] == sha(v1.ROOT / 'economic_single_period.json')
    assert summary['profile_sha256'] == '280c4057c86c24cd66ca644720ee2daf0020f4463f76b8372e404e922bf404ea'
    assert {r['base_case_id'] for r in tables['simulation.csv'] if r['candidates'] == 1} == {
        'S01', 'S06', 'S08', 'M03', 'M05', 'M07'}


def test_sparse_quota_and_deterministic_remainders():
    assert apportion({'b': 1, 'a': 1, 'c': 0}, 1) == {'a': 1}
    assert apportion({}, 0) == {}
    cells = {(1, 'S01'): 2, (1, 'S02'): 1, (3, 'S01'): 1, (3, 'S03'): 23}
    for n in range(28):
        allocated = quota(cells, n)
        assert sum(allocated.values()) == n
        assert all(0 <= count <= cells[key] for key, count in allocated.items())
    with pytest.raises(ValueError, match='capacity'):
        quota(cells, 28)


def test_development_selection_and_implicit_batches_exclude_holdout():
    dev = {p.stem for p in development_paths()}
    assert len(dev) == 105
    assert not dev.intersection(r['base_case_id'] for r in rows(ROOT / 'holdout.csv'))
    args = ['--dataset', str(ROOT), '--models', '6', '--solver', 'alns', '--seconds', '1', '--dry-run']
    jobs = batch(args)['jobs']
    assert {job['base_case_id'] for job in jobs} == dev
    assert Counter(job['size'] for job in jobs) == {'small': 35, 'medium': 35, 'large': 35}
    assert len(batch(args + ['--sizes', 'small'])['jobs']) == 35
    assert len(batch(['--dataset', str(v1.ROOT)] + args[2:])['jobs']) == 15
    assert len(batch(['--dataset', str(BENCHMARK_ROOT)] + args[2:])['jobs']) == 27


def test_locked_inputs_reject_substitution_and_nonempty_output(tmp_path):
    folder = tmp_path / 'relocated'
    build(folder)
    assert check(folder) == 160
    with pytest.raises(FileExistsError):
        build(folder)
    dev = development_paths(folder)
    shutil.copyfile(folder / 'holdout.csv', folder / 'development.csv')
    with pytest.raises(ValueError, match='development.csv'):
        development_paths(folder)
    with pytest.raises(ValueError, match='reconstruction differs'):
        check(folder)
    assert len(dev) == 105


@pytest.mark.parametrize('replacement', [None, BENCHMARK_ROOT / 'economic.json', v1.ROOT / 'economic.json'])
def test_missing_or_changed_rates_cannot_fall_back_when_copied(tmp_path, replacement):
    case = tmp_path / 'renamed/small/CS1_007_R01.csv'
    case.parent.mkdir(parents=True)
    for name in (case.name, 'config.json'):
        shutil.copyfile(ROOT / 'small' / name, case.parent / name)
    if replacement:
        shutil.copyfile(replacement, case.parents[1] / 'economic.json')
    with pytest.raises(ValueError, match='dataset rates'):
        load_routing_case(case, model=6)
    shutil.copyfile(ROOT / 'economic.json', case.parents[1] / 'economic.json')
    cfg, fleet = load_routing_case(case, model=6)
    assert cfg['dataset_version'] == 'jakarta_v2'
    assert load_instance(cfg, fleet).distance_cost == {'e1': .6592, 'e2': .19288}


def test_lineage_rejects_original_delivery_reuse_and_bad_clock():
    populations, _, _ = raw_population()
    ref = rows(ROOT / 'sample_lineage.csv')[0]
    order = next(r for r in rows(ROOT / 'small/CS1_007_R01.csv') if r['node_id'] == ref['node_id'])
    key, raw = check_order('CS1', ref, order, populations['CS1'])
    assert key == (ref['source_file'], int(ref['source_line'])) and raw['eligible']
    old = rows(v1.ROOT / 'sample_lineage.csv')[0]
    with pytest.raises(ValueError, match='ineligible'):
        check_order('CS1', old, order, populations['CS1'])
    with pytest.raises(ValueError, match='order conversion'):
        check_order('CS1', ref, dict(order, pickup_ready=order['delivery_ready']), populations['CS1'])
