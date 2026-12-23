"""Sensitivity of the six tight-50 pressure cases to the export reserve.

Both policies still have six seconds total. Keep the original pressure
protocol, payment, actual waits and evidence separate from the main panel.
"""
import argparse
from contextlib import contextmanager
from pathlib import Path

from . import v12_pressure as pressure, v12_search as search
from .gap_panel import require, source

RESERVE = .30
original_settings = pressure.settings
original_worker = pressure.test_job


def settings():
    cfg = original_settings()
    require(cfg['seconds'] == 6. and cfg['margin'] == .6 and
            all(j['scenario'] == 'tight' and j['orders'] == 50 for j in cfg['tasks']), 'Pressure domain')
    return dict(cfg, margin=RESERVE, reserve_source=source('v12_reserve'))


@contextmanager
def reserve():
    old = search.MARGIN, search.joint.MARGIN
    try:
        search.MARGIN = search.joint.MARGIN = RESERVE
        yield
    finally:
        search.MARGIN, search.joint.MARGIN = old


def worker(j, arm, lane, delay):
    # Spawned workers do not inherit the parent's module bindings.
    with reserve():
        return original_worker(j, arm, lane, delay)


def run(root, check=False):
    require(pressure.settings is original_settings and pressure.test_job is original_worker,
            'Nested pressure experiment')
    try:
        pressure.settings, pressure.test_job = settings, worker
        if not check:
            pressure.experiment(root)
        # The inherited V11 audit also checks the internal search stop.
        with reserve():
            pressure.replay(root, check)
    finally:
        pressure.settings, pressure.test_job = original_settings, original_worker


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    run(args.root, args.check)
