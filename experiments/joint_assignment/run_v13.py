"""Fresh V13 three-way development panel, retaining the V12 matched-start protocol."""
import argparse
import os
from pathlib import Path
from time import perf_counter

from . import panel_acceptance, run_v12 as protocol, v13_search as search
from .gap_panel import problem, source

SOURCES = ('run_v13', 'v13_search', 'repair_pairs', 'phase5', 'run_acceptance', 'compare_collection',
           'phase8_pilot', 'common', 'small')


def settings():
    plan = protocol.settings()
    plan['sources'].update({name: source(name) for name in SOURCES})
    return dict(plan, margin=search.MARGIN, reserves=search.RESERVES, version='V13',
                gates=[*plan['gates'], 'all_partner_and_final_passes_complete',
                       'no_persistent_joint_losses_on_full_panel'])


def task(j, arm, lane):
    p = problem(j).with_options(free_assignment=True, pool_max=j['cap'])
    with panel_acceptance.isolated():
        protocol._BARRIER.wait(timeout=60)
        begin = perf_counter()
        raw = search.solve(p, j['policy'])
        end = perf_counter()
    return dict(arm=arm, lane=lane, job=j, pid=os.getpid(), begin=begin, end=end, **raw)


def run(root, cfg, resume=False):
    # Pass the V13 callable to each spawned process. The admission controller,
    # barrier, per-case rotation, signed receipts and crash checks are unchanged.
    with search.bindings((protocol, 'task', task)):
        protocol.run(root, cfg, resume)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, settings(), args.resume)
