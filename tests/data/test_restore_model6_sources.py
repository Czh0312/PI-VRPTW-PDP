from hashlib import sha256
import json

from tools.data.restore_model6_sources import publish, verify


def test_restore_published_sources_with_an_unrelated_windows_run(tmp_path):
    payload = b'print("frozen")\n'
    source = tmp_path / 'study/run/source_snapshot/models/solver.py'
    source.parent.mkdir(parents=True)
    source.write_bytes(payload)
    manifest = source.parents[2] / 'manifest.json'
    manifest.write_text(json.dumps({'source_sha256': {'models/solver.py': sha256(payload).hexdigest()}}))
    publish(tmp_path)
    source.unlink()

    unrelated = tmp_path / 'legacy/run/source_snapshot/models/solver.py'
    unrelated.parent.mkdir(parents=True)
    unrelated.write_bytes(b'print("legacy")\n')
    manifest = unrelated.parents[2] / 'manifest.json'
    manifest.write_text(json.dumps({'source_sha256': {
        r'models\solver.py': sha256(unrelated.read_bytes()).hexdigest(),
    }}))

    result = verify(tmp_path, restore=True)
    assert result['restored_files'] == 1
    assert result['unindexed_snapshots'] == ['legacy/run/source_snapshot']
    assert source.read_bytes() == payload
    assert unrelated.read_bytes() == b'print("legacy")\n'
