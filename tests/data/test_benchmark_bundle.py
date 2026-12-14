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
