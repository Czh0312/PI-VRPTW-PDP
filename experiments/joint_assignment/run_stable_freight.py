"""Replace the timed freight stage only. Preserve V10 joint scores and replay V9 locked dispatch."""
import argparse
from pathlib import Path

from tools.data.build_jakarta_v2 import rows
from . import fair_panel, run_cached, run_fair, stable_freight as freight
from .fair_panel import ARMS, key
from .gap_panel import caps, check_first, problem, read, require, sha, source
from .guard_retained import PRIMARY
from .phase8_pilot import source_hashes

JOINT = PRIMARY.parent/'m6_joint_v10_cached_20261218'
LOCKS = {PRIMARY: '15733faa78f5aeb83cacc083cc3fb960c9dfd6590648ca0df1b542d42e35e154',
         JOINT: '50f249ee985c7af2cba5c0aac93e1bb2afc12f766678c021a64cfba081d350c3'}


def reference(root):
    path = root/'evidence/files.json'
    require(sha(path) == LOCKS[root], path)
    index = read(path)
    for name in ('plan.json', 'dispatch.json', 'audit/pairs.csv', 'audit/stability.json', 'audit/runs.csv',
                 'audit/comparisons.csv', 'audit/freight.csv'):
        require(sha(root/name) == index[name], root/name)
    return index


def plan():
    for base in LOCKS:
        reference(base)
    cfg, details = run_cached.settings()
    require(cfg == read(JOINT/'plan.json') and details == read(JOINT/'dispatch.json')
            and read(JOINT/'audit/stability.json')['accepted'], 'V10 drift')
    pairs = rows(JOINT/'audit/pairs.csv')
    changed = [t['key'] for t in pairs if not int(t['sequential_same_final'])]
    work = [t['key'] for t in pairs if not int(t['sequential_same_schedule_work'])]
    jobs = [j for j in cfg['tasks'] if j['policy'] == 'sequential']
    require(len(changed) == 23 and len(work) == 59 and len(jobs) == len(pairs) == 280
            and cfg['freight_seconds'] == freight.BUDGET and cfg['freight_iterations'] == freight.LIMIT
            and cfg['workers'] == 3 and cfg['seed'] == 42, 'Development protocol')
    modules = ('stable_freight', 'run_stable_freight', 'stable_search', 'stable_seed', 'return_waves',
               'fair_panel', 'run_fair', 'run_repair', 'locked_repair', 'acceptance_search', 'gap_search',
               'van_queue', 'van_dispatch', 'van_screen', 'wave_candidates', 'dispatch_v2', 'wash_schedule',
               'route_search', 'repair_search', 'gap_panel', 'strict_experiment')
    return dict(cfg, tasks=jobs, old_changed=changed, old_work=work, seven=details['targets'],
                models=source_hashes(), sources={n: source(n) for n in modules},
                archives={k.name: v for k, v in LOCKS.items()}, reserve=freight.RESERVE,
                steps=freight.stable_search.ALNS_STEPS, finalists=freight.stable_search.FINALISTS,
                joint=JOINT.name, locked='locked_repair_v9', comparison='both directions independently')


def transport(root, arm, j):
    dest = caps.first_path(root/arm, j)
    require(j['cap'] == j['boxes'] and j['policy'] == 'sequential' and not dest.exists(), dest)
    p = problem(j).with_options(free_assignment=True, pool_max=j['boxes'], objective='transport')
    rec = freight.search(p)
    caps.save(dest, dict(sha256=j['sha256'], seed=j['seed'], arm=arm, **rec))
    return dict(key=j['key'], wall=rec['wall'], cpu=rec['cpu'], cutoff=rec['cutoff'], sha256=sha(dest))


def payments(root, cfg):
    paid = {a: {} for a in ARMS}
    for f in sorted((root/'freight').glob('*.json')):
        wave = read(f)
        for row in wave['results']:
            require(not row['cutoff'] and row['wall'] <= cfg['freight_seconds'], ('Incomplete freight', f))
            paid[wave['arm']][row['key']] = row['sha256']
    codes = {a: {} for a in ARMS}
    for a in ARMS:
        require(len(paid[a]) == len(cfg['first']) == 70, a)
        for j in cfg['first']:
            code = paid[a][j['key']]
            rec = check_first(caps.first_path(root/a, j), j, code)
            require(rec['arm'] == a and not rec['cutoff'] and rec['wall'] <= cfg['freight_seconds'], j['key'])
            codes[a][key(j)] = code
    return codes


def run(root, resume=False):
    cfg = plan()
    if not resume:
        root.mkdir(parents=True, exist_ok=False)
        caps.save(root/'plan.json', cfg)
        for arm in ARMS:
            (root/arm/'transport').mkdir(parents=True)
            (root/arm/'routes').mkdir()
    require(read(root/'plan.json') == cfg, 'Changed protocol')
    if not (root/'paid.json').exists():
        fair_panel.waves(root, 'freight', cfg, transport, resume)
        caps.save(root/'paid.json', payments(root, cfg))
        resume = False
    require(read(root/'paid.json') == payments(root, cfg), 'Payment drift')
    fair_panel.waves(root, 'dispatch', cfg, run_fair.solve, resume)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, args.resume)
