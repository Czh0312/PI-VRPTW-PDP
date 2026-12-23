"""Independent full-pool price proposals for the new V11 domain, paid in full per cap."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import panel_acceptance as panel
from .gap_panel import caps, read, require, sha, source, threads

REFERENCE = panel.ARCHIVE.parent/'m6_joint_panel_20261218'
MANIFEST = 'b4e11f1818349d3a17eee5ee21a17ad5213d068940b94b5d30abfa4266b63192'


def settings():
    cfg = panel.plan()
    require(sha(REFERENCE/'evidence/files.json') == MANIFEST and
            sha(REFERENCE/'plan.json') == read(REFERENCE/'evidence/files.json')['plan.json']
            and read(REFERENCE/'plan.json') == cfg, 'Development protocol changed')
    jobs = [j for j in cfg['tasks'] if j['policy'] == 'joint']
    require(len(jobs) == 980 and len(cfg['first']) == 245 and
            all(j['orders'] in (7, 20) or j['scenario'] == 'tight' for j in jobs), 'Unexpected V11 scope')
    return dict(cfg, tasks=jobs, reference=MANIFEST, generator=source('v11_supply'))


def run(root, resume=False):
    cfg = settings()
    if not resume:
        root.mkdir(parents=True, exist_ok=False)
        caps.save(root/'supply.json', cfg)
        for arm in cfg['arms']:
            (root/arm/'transport').mkdir(parents=True)
    require(read(root/'supply.json') == cfg and not (root/'plan.json').exists(), 'Changed or consumed proposals')
    if resume:
        logs = sorted((root/'freight').glob('*.json'))
        require(logs and not read(logs[-1])['slots'], 'Only resume a deferred wave')
    threads()
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        panel.waves(root, 'freight', cfg, pool)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, args.resume)
