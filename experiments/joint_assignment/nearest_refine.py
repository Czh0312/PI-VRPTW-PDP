"""Compare linked dispatches with the complete nearest-site recovery on the same clock."""
import argparse
from collections import Counter
from pathlib import Path
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from . import dispatch_v2, fair_panel, nearest_recovery as base, phase5, turnover_search as search
from .common import EPS
from .gap_panel import ARCHIVE, caps, problem, read, require, route, sha, source
from .stable_seed import identity

PREVIOUS = ARCHIVE.parent/'m6_nearest_recovery_20261218'
LOCK = 'f56c2d456732821a165ec9012f1b42eaa0999ccff40cd61bfa460f53f0cc64f4'


def schedule(p):
    start, cpu = perf_counter(), process_time()
    prefix = base.schedule(p)
    q = p.assigned(input_assignment(p))
    incumbent = prefix['result']
    old = incumbent['info']
    price = old.get('objective', float('inf'))
    best = None
    counts = Counter(evaluated=0, plans=0)
    changes = []

    def offer(r, kind):
        nonlocal price, best
        audit = r['audit']
        if audit['objective'] < price-EPS:
            price, best = audit['objective'], r
            changes.append(dict(stage=kind, seconds=perf_counter()-start, objective=price,
                                pool=r['container_pool_size'], transport_cost=audit['transport_cost']))

    limit = base.LIMIT-max(old['evaluations'], old['iterations'])
    detail, cut = search.search(q, start+base.SECONDS-base.MARGIN, counts, limit, offer)
    elapsed = perf_counter()-start
    info = dict(old, method='nearest_refine', incumbent_history=old['incumbent_history']+changes,
                iterations=old['iterations']+counts['plans'])
    r = dispatch_v2._finalize(q, dict(incumbent, info=info), best or incumbent, input_assignment(q), counts, start)
    info['incumbent_history'].pop()
    info['warm_start_retained'] = old['warm_start_retained'] and best is None
    r.update(solver='nearest_refine', solver_module='experiments.joint_assignment.nearest_refine')
    r.pop('audit')
    require(max(info['iterations'], info['evaluations']) <= base.LIMIT, 'Iteration accounting')
    phase5.check(q, r)
    return dict(prefix=prefix, result=r, final_id=identity(r, q), shapes=detail, search_seconds=elapsed,
                cutoff=prefix['cutoff'] or cut, wall=perf_counter()-start, cpu=process_time()-cpu)


def previous():
    path = PREVIOUS/'evidence/files.json'
    require(sha(path) == LOCK, path)
    index = read(path)
    for name in ('plan.json', 'audit/pairs.csv', 'audit/stability.json'):
        require(sha(PREVIOUS/name) == index[name], name)
    return index


def plan():
    previous()
    cfg = base.plan()
    require(cfg == read(PREVIOUS/'plan.json') and read(PREVIOUS/'audit/stability.json')['stable'], PREVIOUS)
    return dict(cfg, previous=LOCK, layouts=search.MAX_PLANS, keep=search.KEEP, sources={
        **cfg['sources'], **{n: source(n) for n in ('nearest_refine', 'turnover_search', 'gap_search', 'route_search')}})


def solve(root, arm, j):
    path = route(root, arm, j)
    require(not path.exists(), path)
    rec = schedule(problem(j).with_options(pool_max=j['cap'], free_assignment=True))
    caps.save(path, dict(arm=arm, job=j, **rec))
    return dict(key=j['key'], wall=rec['wall'], cpu=rec['cpu'], cutoff=rec['cutoff'], sha256=sha(path))


def run(root, resume=False):
    cfg = plan()
    if not resume:
        root.mkdir(exist_ok=False, parents=True)
        for a in cfg['arms']:
            (root/a/'routes').mkdir(parents=True)
        caps.save(root/'plan.json', cfg)
    require(read(root/'plan.json') == cfg, 'Protocol changed')
    fair_panel.waves(root, 'dispatch', cfg, solve, resume)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    run(args.root, args.resume)
