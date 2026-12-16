import hashlib
import json
import shutil
from zipfile import ZipFile

import pytest

from experiments.runs.run_current_benchmark import main as run_benchmark
from tools.configuration.loader import BENCHMARK_ROOT
from tools.data.benchmark_bundle import BUNDLE_FORMAT, restore_bundle, run_frozen_benchmark
from tools.data.build_current_benchmark import read, write


def test_bundle_reruns_after_external_dataset_is_removed(tmp_path):
    inputs = tmp_path / 'external_inputs'
    dataset = inputs / 'dataset'
    scale = dataset / 'small'
    scale.mkdir(parents=True)
    shutil.copyfile(BENCHMARK_ROOT / 'small/S01.csv', scale / 'S01.csv')
    fleet = inputs / 'fleet.json'
    shutil.copyfile(BENCHMARK_ROOT / 'small/config.json', fleet)
    write(scale / 'config.json', {'$include': [str(fleet)]})
    evidence = inputs / 'evidence.json'
    write(evidence, {'scenario': 'test fixture'})
    rates = inputs / 'rates.json'
    write(rates, {**read(BENCHMARK_ROOT / 'economic.json'), 'evidence_file': str(evidence)})
    write(dataset / 'economic.json', {'$include': [str(rates)]})

    output = tmp_path / 'original'
    original = run_benchmark([
        '--dataset', str(dataset), '--models', '1', '--cases', 'S01', '--solver', 'alns',
        '--seconds', '1', '--output', str(output), '--replay-bundle', '--fixed-work-window',
    ])
    assert len(original) == 1 and original[0]['periodic_replay']
    shutil.rmtree(inputs)

    restored = tmp_path / 'restored'
    metadata = restore_bundle(output / 'replay.zip', restored)
    assert '--fixed-work-window' in metadata['arguments']
    assert 'workspace/experiments/runs/run_current_benchmark.py' in metadata['files']
    assert 'workspace/pyproject.toml' in metadata['files']
    assert metadata['environment']['python']
    assert read(restored / 'original/summary.json') == original
    rerun = run_frozen_benchmark(restored / 'workspace', metadata['arguments'], restored / 'rerun')
    assert len(rerun) == 1 and rerun[0]['periodic_replay']

    before = read(restored / 'original/M1_S01/manifest.json')
    after = read(restored / 'rerun/M1_S01/manifest.json')
    assert before['source_sha256'] == after['source_sha256']
    assert sorted(before['input_sha256'].values()) == sorted(after['input_sha256'].values())
    assert before['economic_profile_hash'] == after['economic_profile_hash']
    assert before['evidence_hash'] == after['evidence_hash']


def test_bundle_rejects_corruption_without_publishing_restore(tmp_path):
    bundle = tmp_path / 'damaged.zip'
    destination = tmp_path / 'restored'
    original = b'original input'
    good_file = 'original/plan.json'
    damaged_file = 'workspace/data.csv'
    hashes = {name: hashlib.sha256(original).hexdigest() for name in (good_file, damaged_file)}
    with ZipFile(bundle, 'w') as archive:
        archive.writestr('replay.json', json.dumps(dict(format=BUNDLE_FORMAT, arguments=[], files=hashes)))
        archive.writestr(good_file, original)
        archive.writestr(damaged_file, b'changed input')
    with pytest.raises(ValueError, match='SHA256 mismatch'):
        restore_bundle(bundle, destination)
    assert not destination.exists()


def test_m6_free_assignment_round_trips_through_replay_arguments(tmp_path):
    output = tmp_path / 'batch'
    result, = run_benchmark([
        '--models', '6', '--cases', 'S03', '--solver', 'alns', '--seconds', '1',
        '--output', str(output), '--replay-bundle', '--m6-free-assignment',
    ])
    assert result['free_assignment'] and result['periodic_replay']
    assert read(output / 'plan.json')['m6_free_assignment']
    assert read(output / 'M6_S03/result.json')['assignment']
    with ZipFile(output / 'replay.zip') as archive:
        assert '--m6-free-assignment' in json.loads(archive.read('replay.json'))['arguments']


def test_mixed_packaging_always_uses_one_window_and_stamps_profile(tmp_path, monkeypatch):
    from experiments.runs import run_current_benchmark as runner
    from models.common.cycle import load_instance
    from models.common.no_batch import load_instance as load6

    clocks, profiles = set(), set()

    def record(cfg, fleet, **kwargs):
        p = (load6 if cfg['model'] == 6 else load_instance)(cfg, fleet)
        day = p.operating_policy
        clocks.add((day.minutes(day.cycle_start), day.minutes(day.cycle_end)))
        profiles.add(p.cost_profile.hash)
        return {'info': {'status': 'CHECKED'}}

    monkeypatch.setattr(runner, 'run_case', record)
    monkeypatch.setattr(runner, 'run_no_batch', record)
    monkeypatch.setattr(runner, 'git_provenance', lambda: {})
    monkeypatch.setattr(runner, 'project_source_files', lambda: [])
    result = run_benchmark(['--models', '1', '2', '3', '4', '5', '6', '--cases', 'S01',
                            '--solver', 'alns', '--seconds', '1', '--output', str(tmp_path)])
    assert [r['status'] for r in result] == ['CHECKED'] * 6
    plan = read(tmp_path / 'plan.json')
    assert clocks == {(480, 1260)} and plan['fixed_work_window']
    assert profiles == {plan['economic_profile_hash']}


def test_mixed_prices_fail_before_first_solve(tmp_path, monkeypatch):
    from experiments.runs import run_current_benchmark as runner
    load = runner.load_routing_case

    def different_profiles(path, **kwargs):
        cfg, fleet = load(path, **kwargs)
        if cfg['model'] == 4:
            cfg['economic_config'] = 'data/jakarta/economic.json'
        return cfg, fleet

    monkeypatch.setattr(runner, 'load_routing_case', different_profiles)
    monkeypatch.setattr(runner, 'run_case', lambda *a, **k: pytest.fail('started solver'))
    with pytest.raises(ValueError, match='different economic profiles'):
        run_benchmark(['--dataset', 'data/jakarta', '--models', '3', '4', '--cases', 'CS1_007',
                       '--solver', 'alns', '--seconds', '1', '--output', str(tmp_path)])
