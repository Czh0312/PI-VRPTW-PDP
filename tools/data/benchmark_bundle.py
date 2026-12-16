"""Save, verify, and rerun a frozen current benchmark study."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import hashlib
from importlib.metadata import distributions
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from tools.configuration.benchmark import load_case
from tools.configuration.loader import (
    BENCHMARK_ROOT, PROJECT_ROOT, config_sources, load_json, resolve_project_path,
)
from tools.configuration.snapshots import collect_source_hashes, git_provenance, project_source_files
from tools.data.build_current_benchmark import read, write
from tools.data.restore_model6_sources import relative_path


BUNDLE_FORMAT = 'current_benchmark_replay_v1'
INPUT_PATHS = '_replay/input_paths.json'


def freeze_dataset(workspace, dataset, cases):
    """Preserve the selected tables, composed configs, and their original references."""
    dataset = Path(os.path.abspath(dataset))
    dataset_path = (dataset.relative_to(PROJECT_ROOT) if dataset.is_relative_to(PROJECT_ROOT)
                    else Path('_replay/dataset') / dataset.name)
    copies, destinations, bindings = {}, {}, {}

    def copy_input(source, target=None):
        if target is None:
            target = copies.get(source, Path('_replay/inputs') / str(len(copies)) / source.name)
        destination = workspace / target
        if target not in destinations:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            destinations[target] = source
        elif destinations[target] != source:
            raise ValueError(f'Conflicting frozen inputs for {target}')
        copies.setdefault(source, target)
        return target

    def copy_config(reference, target=None):
        primary = resolve_project_path(reference).resolve()
        for dependency in config_sources(reference):
            staged = copy_input(dependency, target if dependency == primary else None)
            for include in read(workspace / staged).get('$include', []):
                included = resolve_project_path(include).resolve()
                bindings[include] = copies[included].as_posix()
        bindings[str(reference)] = copies[primary].as_posix()

    for case in cases:
        scale = dataset_path / case.parent.name
        copy_input(case.resolve(), scale / case.name)
    for scale in dict.fromkeys(case.parent for case in cases):
        copy_config(scale / 'config.json', dataset_path / scale.name / 'config.json')

    economic = Path(load_case(cases[0])['economic_config'])
    economic_dir = (dataset_path if economic.parent == dataset.resolve()
                    else BENCHMARK_ROOT.relative_to(PROJECT_ROOT))
    copy_config(economic, economic_dir / economic.name)
    evidence = load_json(economic).get('evidence_file')
    if evidence:
        copy_config(evidence)
    write(workspace / INPUT_PATHS, bindings)
    return dataset_path


def run_frozen_benchmark(workspace, arguments, output):
    command = [sys.executable, '-E', '-B', '-m', 'experiments.runs.run_current_benchmark',
               *arguments, '--replay-input-paths', INPUT_PATHS, '--output', str(output)]
    subprocess.run(command, cwd=workspace, check=True)
    return read(output / 'summary.json')


def transfer(source, target):
    """Hash the same bytes that are written, or consume a stream to verify it."""
    digest = hashlib.sha256()
    for block in iter(lambda: source.read(1024 * 1024), b''):
        digest.update(block)
        if target is not None:
            target.write(block)
    return digest.hexdigest()


def write_bundle(workspace, output, metadata):
    with TemporaryDirectory(prefix='.replay-', dir=output) as temporary:
        target = Path(temporary) / 'replay.zip'
        hashes = {}
        with ZipFile(target, 'w', compression=ZIP_DEFLATED) as archive:
            for prefix, directory in (('workspace', workspace), ('original', output)):
                for path in sorted(directory.rglob('*')):
                    relative = path.relative_to(directory)
                    if path == target or not path.is_file():
                        continue
                    if prefix == 'original' and 'source_snapshot' in relative.parts:
                        continue
                    name = f'{prefix}/{relative.as_posix()}'
                    relative_path(name)
                    with path.open('rb') as source, archive.open(name, 'w', force_zip64=True) as member:
                        hashes[name] = transfer(source, member)
            archive.writestr('replay.json', json.dumps({**metadata, 'files': hashes}, ensure_ascii=False, indent=2))
        target.replace(output / target.name)


def create_bundle(dataset, plan, output, *, per_run_snapshot=False):
    """Run from a single frozen workspace and publish a replay bundle locally."""
    cases = [resolve_project_path(path) for path in dict.fromkeys(job['case_path'] for job in plan['jobs'])]
    with TemporaryDirectory(prefix='benchmark-replay-') as temporary:
        staging = Path(temporary)
        workspace = staging / 'source_snapshot'
        sources = project_source_files(('models', 'cli', 'experiments', 'tools'))
        collect_source_hashes(staging, [*sources, PROJECT_ROOT / 'pyproject.toml'])
        dataset_path = freeze_dataset(workspace, dataset, cases)
        models = sorted({job['model'] for job in plan['jobs']})
        arguments = ['--dataset', dataset_path.as_posix(), '--models', *map(str, models),
                     '--solver', plan['solver'], '--seconds', str(plan['seconds_per_case']),
                     '--seed', str(plan['seed'])]
        if per_run_snapshot:
            arguments.append('--per-run-snapshot')
        if plan.get('fixed_work_window'):
            arguments.append('--fixed-work-window')
        if plan.get('m6_free_assignment'):
            arguments.append('--m6-free-assignment')
        metadata = dict(
            format=BUNDLE_FORMAT, arguments=arguments, **git_provenance(),
            environment=dict(python=sys.version, system=platform.system(), machine=platform.machine(),
                             packages={dist.metadata['Name']: dist.version for dist in distributions()
                                       if dist.metadata.get('Name')}),
        )
        results = run_frozen_benchmark(workspace, arguments, output)
        write_bundle(workspace, output, metadata)
    print(f'Replay bundle: {output / "replay.zip"}')
    return results


def verify(archive, destination=None):
    """Verify every archived file and optionally write it to a staging directory."""
    metadata = json.loads(archive.read('replay.json'))
    if not isinstance(metadata, dict) or metadata.get('format') != BUNDLE_FORMAT:
        raise ValueError('Unsupported benchmark replay format')
    arguments = metadata.get('arguments')
    if not isinstance(arguments, list) or not all(isinstance(arg, str) for arg in arguments):
        raise ValueError('Invalid benchmark arguments in replay.json')
    hashes = metadata.get('files')
    if not isinstance(hashes, dict) or not hashes:
        raise ValueError('Missing file hashes in replay.json')
    expected_names = set(hashes) | {'replay.json'}
    names = archive.namelist()
    if len(names) != len(expected_names) or set(names) != expected_names:
        raise ValueError('Archive entries differ from replay.json')
    for name, expected in hashes.items():
        relative = relative_path(name)
        if len(relative.parts) < 2 or relative.parts[0] not in ('workspace', 'original'):
            raise ValueError(f'Unexpected replay file: {name}')
        target = destination / relative if destination is not None else None
        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(name) as member, (target.open('xb') if target is not None else nullcontext()) as output:
            if transfer(member, output) != expected:
                raise ValueError(f'SHA256 mismatch: {name}')
    return metadata


def restore_bundle(bundle, destination=None):
    with ZipFile(bundle) as archive:
        if destination is None:
            return verify(archive)
        if destination.exists() or destination.is_symlink():
            raise ValueError(f'Use a new restore directory: {destination}')
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix='.benchmark-restore-', dir=destination.parent) as temporary:
            restored = Path(temporary) / 'restored'
            restored.mkdir()
            metadata = verify(archive, restored)
            write(restored / 'replay.json', metadata)
            restored.rename(destination)
        return metadata


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('--restore', type=Path, help='Restore into a new directory after checking all hashes')
    parser.add_argument('--rerun', action='store_true', help='Execute the restored benchmark using this Python')
    args = parser.parse_args(argv)
    if args.rerun and args.restore is None:
        parser.error('--rerun requires --restore')
    destination = args.restore.absolute() if args.restore else None
    try:
        metadata = restore_bundle(args.bundle, destination)
        print(f'Verified {len(metadata["files"])} files', flush=True)
        if destination is not None:
            print(f'Restored: {destination}', flush=True)
        if args.rerun:
            results = run_frozen_benchmark(destination / 'workspace', metadata['arguments'], destination / 'rerun')
            if any(row['status'] == 'ERROR' for row in results):
                parser.exit(1, f'Rerun had errors. See {destination / "rerun/summary.json"}\n')
    except (BadZipFile, KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
