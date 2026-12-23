"""V14 final allocation: share terminal time between tight 50-order schedules only."""
import argparse
from contextlib import contextmanager
from pathlib import Path

from . import run_v14 as original, v14_search as solver
from .gap_panel import source
from .v13_search import bindings

PENDING = .10
parent_guard = solver.guarded
parent_task = original.task


def settings():
    plan = original.settings()
    plan['sources']['v14_final'] = source('v14_final')
    return dict(plan, version='V14-final', boundary_required=True,
                reserves=dict(plan['reserves'], pending_tight50=PENDING))


@contextmanager
def share(policy, events, end):
    # Enter the V14 guard first: initial, proposal and locked holds never shrink.
    with parent_guard(policy, events, end):
        finish = solver.search.v11_pairs.polish

        def last_pass(planner, q, seed, stop, counts, limit):
            # Ordinary and mixed 50-order joint runs use the separate V10 branch.
            # Only the number of *remaining distinct* schedules affects this pass.
            if policy == 'joint' and q.order_count == 50:
                with bindings((solver.search, 'FINAL', PENDING)):
                    return finish(planner, q, seed, stop, counts, limit)
            return finish(planner, q, seed, stop, counts, limit)

        with bindings((solver.search.v11_pairs, 'polish', last_pass)):
            yield


def task(j, arm, lane):
    with bindings((solver, 'guarded', share)):
        return parent_task(j, arm, lane)


def run(root, resume=False):
    with bindings((original, 'task', task)):
        original.run(root, settings(), resume)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, args.resume)
