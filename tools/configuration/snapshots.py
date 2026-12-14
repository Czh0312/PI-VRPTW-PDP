"""Freeze composed configuration as self-contained values plus source evidence."""
import hashlib
import json
from pathlib import Path
import subprocess

from .loader import PROJECT_ROOT, config_sources, load_json, resolve_project_path


def git_provenance(root=PROJECT_ROOT):
    """Return lightweight commit and dirty-state metadata without failing outside Git."""
    root = Path(root)
    if not (root / '.git').exists():
        return dict(git_commit=None, git_dirty=None)
    try:
        head = subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'], cwd=root, text=True, stderr=subprocess.DEVNULL
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ['git', '--no-optional-locks', 'status', '--porcelain', '--untracked-files=normal'],
                cwd=root,
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        )
        return dict(git_commit=head, git_dirty=dirty)
    except (OSError, subprocess.SubprocessError):
        return dict(git_commit=None, git_dirty=None)


def project_source_files(roots=('models/routing', 'models/common', 'tools/configuration', 'cli'), root=PROJECT_ROOT):
    """Collect active Python source files included in run provenance manifests."""
    files = {p for folder in roots for p in (root / folder).rglob('*.py')}
    files.update(
        root / rel for rel in ('main.py', 'models/__init__.py', 'tools/__init__.py') if (root / rel).is_file()
    )
    return sorted(files)


def collect_source_hashes(output_dir, sources, *, copy_files=True, root=PROJECT_ROOT):
    """Hash source files and optionally copy them into output_dir/source_snapshot."""
    import shutil

    hashes = {}
    for source in sources:
        relative = source.relative_to(root)
        hashes[str(relative)] = hashlib.sha256(source.read_bytes()).hexdigest()
        if copy_files:
            target = output_dir / 'source_snapshot' / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    return hashes


def freeze_input(source, target, output_root):
    source = resolve_project_path(source).resolve()
    records = {}
    sources = config_sources(source)
    for dependency in sources:
        payload = dependency.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        destination = (target if dependency == source else
                       target.parent / f'parameter_{digest[:16]}_{dependency.name}')
        destination.write_bytes(payload)
        records[str(dependency)] = dict(sha256=digest, snapshot=str(destination.relative_to(output_root)))
    if len(sources) > 1:
        # Workers must not reread live parameters after the experiment starts.
        resolved = target.with_name(target.stem+'_resolved.json')
        resolved.write_text(json.dumps(load_json(source), ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        records[str(source)].update(resolved_snapshot=str(resolved.relative_to(output_root)),
                                    resolved_sha256=hashlib.sha256(resolved.read_bytes()).hexdigest())
    return records
