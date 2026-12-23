"""V14 matched three-process development acceptance, with independent freight per cap."""
import argparse
from pathlib import Path

from . import run_v13, v13_reclaim as previous, v14_search as solver
from .gap_panel import source


def settings():
    cfg = previous.settings()
    cfg['sources'].update({n: source(n) for n in ('run_v14', 'v14_search')})
    return dict(cfg, version='V14', margin=solver.EXPORT,
                reserves=dict(cfg['reserves'], export=solver.EXPORT, final_only=solver.TAIL),
                freeze=['all_nine_panel_gates', 'complete_freight_quotas', 'no_joint_regression_vs_complete_v13',
                        'no_individual_joint_loss', 'no_cut_or_drift_in_matched_delay_tests'])


def task(j, arm, lane):
    with solver.search.bindings((previous, 'parent_solve', solver.solve)):
        return previous.task(j, arm, lane)


def run(root, cfg, resume=False):
    with solver.search.bindings((run_v13, 'task', task)):
        run_v13.run(root, cfg, resume)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, settings(), args.resume)
