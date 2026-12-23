"""V13 validation pass. Return redundant polish time to a pending dispatch.

The decision uses only the two complete timetables already produced in this
solve. Reuse a validated warm-start topology only within that same invocation.
"""
import argparse
from contextlib import contextmanager
from pathlib import Path

from models.routing.model_6.alns.warm_start import from_result
from . import (locked_repair, repair_pairs, repair_search, return_waves, run_v13, stable_search,
               v11_pairs, v13_search as search, van_queue, van_screen)
from .gap_panel import require, source
from .stable_seed import signature

VERSION = 'V13-reclaim'
parent_task = run_v13.task
parent_solve = search.solve
parent_tables = search.base.local_search
WARM_MODULES = (van_screen, van_queue, repair_pairs, repair_search, locked_repair,
                v11_pairs, return_waves, stable_search)


def settings():
    cfg = run_v13.settings()
    cfg['sources']['v13_reclaim'] = source('v13_reclaim')
    return dict(cfg, version=VERSION, release_duplicate=True)


def schedule_key(r):
    """Include everything read by warm_start and the independent M6 timetable audit."""
    return signature([r.get('model'), r.get('policy_version'), r.get('container_pool_size'),
                      'assignment' in r, r.get('assignment'), r['e1_trips'], r['e2_trips']])


def warm_starts(stats):
    saved = {}

    def load(q, result):
        key = q, schedule_key(result)
        if key not in saved:
            saved[key] = from_result(q, result)
            stats['warm_misses'] += 1
        else:
            stats['warm_hits'] += 1
        # A move may change the route lists, the reuse links or the loading floors.
        return saved[key].copy()
    return load


def identical(left, right):
    return all(left[k] == right[k] for k in ('assignment', 'e1_trips', 'e2_trips'))


@contextmanager
def release(log):
    free, locked = search.partnered, search.dispatch_map
    ready = []

    def incumbent(*args):
        result = free(*args)
        ready.append(result['result'])
        return result

    def candidate(p, item, slot, start, stop, limit, events):
        require(slot == len(ready) and slot in (1, 2), 'Retained schedule order')
        if slot == 2 and identical(*ready):
            # The free solution and the first locked timetable will share one
            # final pass. Reserve two passes (including this unknown map).
            stop += search.FINAL
            log['released'] = search.FINAL
        result = locked(p, item, slot, start, stop, limit, events)
        ready.append(result['result'])
        return result

    with search.bindings((search, 'partnered', incumbent), (search, 'dispatch_map', candidate)):
        yield


def solve(p, policy):
    log = dict(released=0.)

    @contextmanager
    def tables(q, start, stats):
        with parent_tables(q, start, stats), release(log):
            reader = warm_starts(stats)
            with search.bindings(*[(mod, 'from_result', reader) for mod in WARM_MODULES]):
                yield

    # Build and destroy the extra tables inside the original timed region.
    with search.bindings((search.base, 'local_search', tables)):
        rec = parent_solve(p, policy)
    rec.update(log)
    return rec


def task(j, arm, lane):
    with search.bindings((search, 'solve', solve)):
        return parent_task(j, arm, lane)


def run(root, resume=False):
    with search.bindings((run_v13, 'task', task)):
        run_v13.run(root, settings(), resume)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, args.resume)
