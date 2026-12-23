"""Run V10 joint dispatch and an unchanged V9 control on fresh freight decisions."""
import argparse
from pathlib import Path
from time import process_time

from tools.data.build_jakarta_v2 import rows
from . import fair_panel, retained_search, run_fair
from .gap_panel import caps, problem, read, require, route, sha, source

PREVIOUS = fair_panel.V9.parent/'m6_fair_v9_20261217'
REFERENCE = '7dbd6fce7b976215d9400afef54f7fd82c22976e36eaad7f06e933edab44ac42'


def settings(root):
    cfg, dispatch = run_fair.settings(root)
    manifest = PREVIOUS/'evidence/files.json'
    require(sha(manifest) == REFERENCE, manifest)
    files = read(manifest)
    for name in ('plan.json', 'dispatch.json', 'paid.json', 'audit/pairs.csv', 'audit/runs.csv',
                 'audit/comparisons.csv', 'audit/shortlist.csv'):
        require(sha(PREVIOUS/name) == files[name], name)
    old = read(PREVIOUS/'dispatch.json')
    require(cfg == read(PREVIOUS/'plan.json') and old['source'] == dispatch['source'] and
            cfg['workers'] == 3 and cfg['seconds'] == 6 and cfg['iterations'] == 100000 and
            dispatch['margin'] == retained_search.MARGIN, 'V9 protocol drift')
    historical = read(PREVIOUS/'paid.json')
    for arm, codes in read(root/'paid.json').items():
        for key, code in codes.items():
            require(all(code != historical[a][key] for a in cfg['arms']), (arm, key))
    pairs = rows(PREVIOUS/'audit/pairs.csv')
    targets = [r['key'] for r in pairs if int(r['both_loss'])]
    require(len(pairs) == 280 and len(targets) == 7 and
            targets == [r['key'] for r in pairs if int(r['any_loss'])], 'V9 paired exceptions')
    dispatch['source'].update({m: source(m) for m in ('run_retained', 'retained_search', 'van_dispatch',
                                                    'van_queue', 'van_screen', 'repair_pairs', 'wash_schedule')})
    return cfg, dict(dispatch, reference=REFERENCE, targets=targets, retain=retained_search.RETAIN,
                     joint='retained_v10', sequential='locked_repair_v9')


def solve(root, arm, job):
    if job['policy'] == 'sequential':
        return run_fair.solve(root, arm, job)
    path = route(root, arm, job)
    require(job['policy'] == 'joint' and not path.exists(), path)
    p = problem(job).with_options(free_assignment=True, pool_max=job['cap'])
    start = process_time()
    rec = retained_search.schedule(p)
    cpu = process_time() - start
    caps.save(path, dict(job=job, arm=arm, cpu=cpu, first_sha256=None, first_seconds=0., **rec))
    return dict(key=job['key'], wall=rec['wall'], cpu=cpu, cutoff=rec['cutoff'], sha256=sha(path))


def run(root, resume=False):
    cfg, dispatch = settings(root)
    if not resume:
        for arm in cfg['arms']:
            (root/arm/'routes').mkdir()
        caps.save(root/'dispatch.json', dispatch)
    require(read(root/'dispatch.json') == dispatch, 'Changed V10 protocol')
    fair_panel.waves(root, 'dispatch', cfg, solve, resume)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, args.resume)
