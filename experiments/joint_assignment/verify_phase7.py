"""Replay the paper, single-batch and M6 schedules, then price only eligible plans."""
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean
from zipfile import ZIP_DEFLATED, ZipFile

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact.free_bounds import bound_info, site_floors
from tools.data.build_current_benchmark import digest, read, write
from .common import ARCHIVE, BOX, EPS, K1, K2, PROFILE, WASH, problems, replay, table_csv
from .phase5_bounds import policy_bounds, stock_floor
from .phase7 import (CAPS, ITERATIONS, PHASE6, REFERENCE, SECONDS, SEEDS, SIZES, inputs, jobs,
                     limits, paths, pool, settings, tight_caps, tight_jobs)
from .phase7_analysis import PAPER, Plan, cheapest, life_check, metrics, price_grid, summarize
from .phase7_fixed import TARGETS, SEED
from .phase7_paper import paper_reference
from .verify_phase5 import load_block, verified_run
from .verify_phase6 import check_block

REVIEW = REFERENCE.with_name('joint_assignment_20261216')/'review'/'reference.json'
RULES = {'fixed': (1, 3), 'joint': (2, 4)}


def check_cases(ps):
    """The van projections and the comparison require the same orders and network."""
    q = ps[6]
    fields = ('id', 'customer', 'satellite', 'count', 'goods_weight', 'service_time', 'delivery_window',
              'release_time', 'pickup_window', 'min_use_time')
    day = ('cycle_start', 'cycle_end', 'e1_load_time', 'e2_dispatch_prep_time', 'e2_return_unload_time',
           'e2_turnaround_time', 'depot_return_unload_time', 'cleaning_duration')
    def signature(p):
        return ([tuple(getattr(o, k) for k in fields) for o in p.orders],
                [getattr(p.operating_policy, k) for k in day], p.satellites, p.depot, vars(p.fleet))
    nodes = q.network.nodes
    for m in (1, 2, 3, 4):
        p = ps[m]
        if signature(p) != signature(q) or p.free_assignment != (m in (2, 4)) or p.reusable != (m > 2):
            raise ValueError('Packaging models do not share physical inputs')
        if any(p.distance(i, j) != q.distance(i, j) or p.travel(i, j) != q.travel(i, j)
               for i in nodes for j in nodes):
            raise ValueError('Network mismatch')
    # Deleting pickup visits in a van trip cannot make its delivery
    # subsequence longer or later. This makes the matching floor valid for M6.
    if any(q.distance(i, j) > q.distance(i, k)+q.distance(k, j)+1e-10 or
           q.travel(i, j) > q.travel(i, k)+q.travel(k, j) for i in nodes for j in nodes for k in nodes):
        raise ValueError('Metric shortcuts unavailable')
    if any(q.distance(o.satellite, o.customer) > min(q.distance(s, o.customer) for s in q.satellites)+EPS
           for o in q.orders):
        raise ValueError('Expected the nearest warehouse assignment')


def plan(source, q, r):
    c = r['cost']['components']
    entry = Plan(source, c['e1_distance'], c['e2_distance'], r['container_pool_size'])
    expected = entry.cost(q) if entry.boxes else entry.transport+q*PAPER
    if abs(expected-r['cost']['total']) > EPS:
        raise ValueError('Unexpected costs in single-period comparison')
    return entry


def archived_plans(path, ps, review):
    """Earlier, independently priced candidates are available only in the pooled analysis."""
    raw = review.read(path.stem+'.json')
    if sha256(raw).hexdigest() != read(REVIEW)['results'][path.stem+'.json']:
        raise ValueError('Review data changed')
    q = ps[6].total
    for m in (3, 6):
        item = read(ARCHIVE/'selected'/path.stem/f'M{m}.json')
        if item['sha_csv'] != digest(path) or item['profile'] != PROFILE.hash:
            raise ValueError('Archive input mismatch')
        replay(ps[m], item['result'])
        yield 'fixed', m, plan(f'archive_M{m}', q, item['result'])
    for name, entry in json.loads(raw).items():
        if not isinstance(entry, dict):
            continue
        for field in ('schedule', 'm4_schedule'):
            if field not in entry:
                continue
            r = entry[field]
            if r['model'] == 4:
                replay(ps[4], r)
                p = plan(f'review_{name}_M4', q, r)
            else:
                a = audit_solution(ps[6].with_options(free_assignment=True), dict(r, assignment=entry['assignment']))
                if not (a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles'] == 2):
                    raise ValueError('Review replay failed')
                p = Plan(f'review_{name}_M6', a['distances']['e1']*K1, a['distances']['e2']*K2,
                         a['minimum_pool_for_schedule'])
            if abs(entry['cost']-p.cost(q)) > EPS or entry['pool'] != p.boxes:
                raise ValueError('Review costs inconsistent')
            yield 'joint', r['model'], p


def load_new(z, name, path, seed, m, pct):
    d = json.loads(z.read(f'{path.stem}/{name}.json'))
    e = d.pop('entry')
    if d != inputs(path, seed, m, pct):
        raise ValueError('Inconsistent packaging trial')
    return e


def observations(path, ps, archives):
    p = ps[6].with_options(free_assignment=True)
    q = p.total
    for seed in SEEDS:
        old = load_block(archives['phase5'], path, p, seed)
        stock = json.loads(archives['phase6'].read(f'stock/{path.stem}_{seed}.json'))
        check_block(stock, path, p, seed, 'stock')
        if stock['first'] != old['first']:
            raise ValueError('Stock reference mismatch')
        for policy, models in RULES.items():
            for m in models:
                entry = load_new(archives['solutions'], f'{seed}_M{m}_100', path, seed, m, 100)
                r = entry['result']
                i = r['info']
                if (r['solver'] != 'alns' or i['seed'] != seed or i['status'] != 'FEASIBLE'
                        or not 0 <= i['iterations'] <= ITERATIONS or not 0 < i['runtime'] <= entry['wall']+.001):
                    raise ValueError(f'Invalid batch trial: {path.stem} M{m}/{seed}')
                replay(ps[m], r)
                yield policy, seed, m, 100, entry, plan(f'M{m}_{seed}', q, r)
            for pct in (*limits(q), *tight_caps(q)):
                if pct in CAPS:
                    entry = old['runs'][str(pct)][policy]
                elif pct in tight_caps(q):
                    entry = load_new(archives['tight'], f'{seed}_{policy}_{pct}', path, seed, 6, pct)
                elif policy == 'joint':
                    entry = stock['runs'][str(pct)][policy]
                else:
                    entry = load_new(archives['solutions'], f'{seed}_M6_{pct}', path, seed, 6, pct)
                target = p.with_options(pool_max=pool(q, pct))
                r = verified_run(target, policy, entry, seed)
                source = f'M6_{policy}_{pct}_{seed}'
                yield policy, seed, 6, pct, entry, plan(source, q, r) if r['feasible'] else None


def certify_paper(path, ps, floors, z):
    for policy, (model, _) in RULES.items():
        p = ps[model]
        proof = paper_reference(p, floors)
        name = f'{path.stem}_M{model}.json'
        if z.mode == 'r':
            saved = json.loads(z.read(name))
            if saved['sha256'] != digest(path) or abs(saved['transport_lower']-proof['transport_lower']) > EPS:
                raise ValueError('Changed paper certificate')
            r = saved['schedule']
        else:
            r = proof['schedule']
            z.writestr(name, json.dumps(dict(**proof, sha256=digest(path)), allow_nan=False))
        if not r:
            raise ValueError(f'Paper bound has no witness: {name}')
        replay(p, r)
        best = plan(f'certified_M{model}', p.total, r)
        if best.boxes or abs(best.transport-proof['transport_lower']) > EPS:
            raise ValueError(f'Paper bound not attained: {name}')
        yield policy, best, dict(case=path.stem, size=p.total, model=model, policy=policy,
                                 transport=best.transport, lower=proof['transport_lower'],
                                 gap=best.transport-proof['transport_lower'], paper=best.transport+p.total*PAPER,
                                 matched_sets=proof['matched_sets'], site_sets=proof['sets'])


def cycle_floors(p, papers):
    """Necessary costs, including a delivery-only relaxation valid after pickup deletion."""
    free, locked = policy_bounds(p)
    home = input_assignment(p)
    stock = {policy: stock_floor(t, physical_bounds(t))
             for policy, t in [('joint', p), ('fixed', p.assigned(home))]}
    for policy, item in papers.items():
        minimum = stock[policy]
        base = max(free['total_cost'], item.transport-EPS/10+BOX*minimum+WASH*p.total)
        if policy == 'fixed':
            base = max(base, locked(home))
        lower = base
        for cap in range(p.total, minimum-1, -1):
            if cap < p.total and p.total == 7 and policy == 'joint':
                target = p.with_options(pool_max=cap)
                lower = max(lower, bound_info(target, site_floors(target, physical_bounds(target)))['total_cost'])
            yield (policy, cap), lower


def wave_plans(path, ps, waves):
    for policy in RULES:
        plans = json.loads(waves.read(f'{path.stem}_{policy}.json'))
        for key, r in plans.items():
            cap = int(key)
            q = ps[6].with_options(free_assignment=policy == 'joint', pool_max=cap)
            a = audit_solution(q, r)
            if (not a['valid'] or not a['periodic_replay']['valid'] or a['periodic_replay']['cycles'] != 2
                    or a['minimum_pool_for_schedule'] != cap):
                raise ValueError(f'Unverified dispatch plan {path.stem}/{policy}/{cap}')
            record = Plan(f'waves_{policy}_{cap}', a['distances']['e1']*K1, a['distances']['e2']*K2, cap)
            if abs(record.cost(q.total)-a['objective']) > EPS:
                raise ValueError('Wave cost mismatch')
            yield policy, 6, record


def fixed_checks(path, p, archive, out):
    for cap in TARGETS[p.total]:
        item = json.loads(archive.read(f'{path.stem}_{cap}.json'))
        r = item.pop('result')
        method = 'exact' if p.total == 7 else 'alns'
        if item != dict(case=path.stem, cap=cap, sha256=digest(path), profile=PROFILE.hash,
                        seed=SEED, method=method, seconds=30 if method == 'exact' else 20):
            raise ValueError('Incorrect fixed follow-up inputs')
        i = r['info']
        if (i['free_assignment'] or i['seed'] != SEED or i['pool_max'] != cap or i['restricted_trip_domain']
                or i['method'] != method or i['objective_mode'] != 'total_cost' or i['proven_infeasible']):
            raise ValueError('Unexpected fixed follow-up result')
        out['fixed_checks'].append(dict(**item, status=i['status'], feasible=r['feasible'],
                                        cost=i.get('objective'), bound=i.get('bound')))
        if r['feasible']:
            replay(p.with_options(pool_max=cap), r)
            yield 'fixed', 6, plan(f'fixed_{method}_{cap}', p.total, r)


def experiment(path, archives, out, cells, trials, lives):
    ps = problems(path)
    check_cases(ps)
    q = ps[6].total
    p = ps[6].with_options(free_assignment=True, pool_max=q)
    floors = site_floors(p, physical_bounds(p))
    papers = {}
    for policy, paper, row in certify_paper(path, ps, floors, archives['paper']):
        out['paper'].append(row)
        papers[policy] = paper
    bounds = dict(cycle_floors(p, papers))
    library = defaultdict(list)
    paid = {}
    case = path.stem
    for policy, seed, m, pct, entry, item in observations(path, ps, archives):
        paid[policy, seed, m, pct] = item, entry['wall']
        out['runs'].append(dict(case=case, size=q, policy=policy, seed=seed, model=m, cap_pct=pct,
                                status=entry['result']['info']['status'], wall=entry['wall'],
                                iterations=entry['result']['info']['iterations'],
                                objective=entry['result']['info'].get('objective')))
        if item:
            if item.transport+EPS < papers[policy].transport:
                raise ValueError(f'Understated transport cost: {case} {item}')
            if m > 2:
                library[policy, m].append(item)
    for label, source in [('archive', archived_plans(path, ps, archives['review'])),
                          ('fixed_check', fixed_checks(path, ps[6], archives['fixed'], out)),
                          ('waves', wave_plans(path, ps, archives['waves']))]:
        for policy, m, item in source:
            library[policy, m].append(item)
            out['supplement'].append(dict(case=case, size=q, policy=policy, model=m, group=label,
                                          **item._asdict(), total=item.cost(q)))
    for row in out['fixed_checks']:
        if row['case'] == case and row['bound'] is not None:
            key = 'fixed', row['cap']
            bounds[key] = max(bounds[key], row['bound'])
    for policy, (paper_id, batch_id) in RULES.items():
        paper = papers[policy]
        physical = min(n for method, n in bounds if method == policy)
        for m in (batch_id, 6):
            plans = library[policy, m]
            def lower(cap):
                if m != 6:
                    return paper.transport+(BOX+WASH)*q
                return bounds[policy, cap]
            for r in plans:
                if (r.boxes < (physical if m == 6 else q) or r.boxes > q
                        or r.cost(q)+EPS < lower(r.boxes) or r.transport+EPS < paper.transport):
                    raise ValueError(f'Inconsistent bound {case} {m} {r}')
            if m == 6:
                for boxes in sorted({x.boxes for x in plans}):
                    choice = cheapest([x for x in plans if x.boxes == boxes], q)
                    out['options'].append(dict(case=case, size=q, policy=policy, boxes=boxes, source=choice.source,
                                               transport=choice.transport, paper_transport=paper.transport))
                profitable = [r for r in plans if r.cost(q) <= paper.transport+PAPER*q+EPS]
                smallest = min(profitable, key=lambda x: (x.boxes, x.cost(q)), default=None)
                a = min(x.boxes for x in plans)
                possible = [n for n in range(physical, q+1) if lower(n) <= paper.transport+PAPER*q+EPS]
                out['minimum'].append(dict(case=case, size=q, policy=policy, physical_lower=physical,
                    economic_lower=min(possible, default=None), min_found=a,
                    min_profitable=smallest.boxes if smallest else None, source=smallest.source if smallest else None,
                    expense=smallest.cost(q) if smallest else None, paper=paper.transport+PAPER*q,
                    saving=paper.transport+PAPER*q-smallest.cost(q) if smallest else None,
                    certified=bool(smallest and smallest.boxes == min(possible))))
                last = float('inf')
                for cap in range(physical, q+1):
                    opts = [x for x in plans if x.boxes <= cap]
                    best = cheapest(opts, q) if opts else None
                    if best and (best.cost(q) > last+EPS or best.cost(q)+EPS < lower(cap)):
                        raise ValueError('Monotonicity or lower bound violation')
                    if best:
                        last = best.cost(q)
                    out['frontier'].append(dict(case=case, size=q, policy=policy, cap=cap,
                        pool=best.boxes if best else None, source=best.source if best else None,
                        cost=best.cost(q) if best else None, paper_star_lower=(lower(cap)-paper.transport)/q,
                        paper_star=(best.cost(q)-paper.transport)/q if best else None))
            for pct in ((*limits(q), *tight_caps(q)) if m == 6 else (100,)):
                cap = pool(q, pct)
                opts = [x for x in plans if x.boxes <= cap]
                value = (paper, opts, lower(cap))
                key = q, policy, m, pct
                cells[key].append(value)
                if m == 6 and opts:
                    lives[key].append((physical, paper, opts))
                label = dict(case=case, size=q, policy=policy, model=m, cap_pct=pct, cap=cap)
                out['cases'].append(dict(**label, source=cheapest(opts, q).source if opts else None,
                                         **summarize(q, cap, [value])))
                for seed in SEEDS:
                    ref, tw = paid[policy, seed, paper_id, 100]
                    r, rw = paid[policy, seed, m, pct]
                    trials[key].append((ref, r, paper))
                    out['paired'].append(dict(**label, seed=seed, paper_wall=tw, cycle_wall=rw, found=bool(r),
                        best_paper_transport=paper.transport, paper_gap=ref.transport-paper.transport,
                        certified_paper_star=metrics(q, [paper], [r])['paper_star'] if r else None,
                        **(metrics(q, [ref], [r]) if r else {})))


def aggregate(cells, trials, lives, out):
    for (q, policy, m, pct), group in cells.items():
        if len(group) != 5:
            raise ValueError('Incomplete hub group')
        cap = pool(q, pct)
        key = dict(size=q, policy=policy, model=m, cap_pct=pct, cap=cap)
        sample = lives[q, policy, m, pct]
        if len(sample) == 5:
            out['lifetimes'].append(dict(**key, **life_check(q, sample)))
        out['summary'].append(dict(**key, **summarize(q, cap, group)))
        out['prices'].extend(price_grid(key, q, group))
        records = trials[q, policy, m, pct]
        ok = [t for t in records if t[1] is not None]
        if len(records) != 5*len(SEEDS):
            raise ValueError('Incomplete trial set')
        valid = len(ok) == len(records)
        row = dict(**key, attempts=len(records), found=len(ok),
                   cheaper=sum(r.cost(q)+EPS < p.transport+PAPER*q for p, r, _ in ok),
                   certified_cheaper=sum(r.cost(q)+EPS < c.transport+PAPER*q for _, r, c in ok))
        if valid:
            papers, cycles, optimum = zip(*ok)
            row.update(**metrics(q, papers, cycles))
            exact = metrics(q, optimum, cycles)
            row.update(certified_paper_star=exact['paper_star'], certified_saving_pct=exact['saving_pct'])
        out['timed'].append(row)


def verify(folder):
    cfg = settings()
    for file in ('settings.json', 'tight_settings.json'):
        data = read(folder/file)
        expected = dict(cfg, workers=data['workers'])
        if file == 'tight_settings.json':
            expected['caps'] = {str(q): list(tight_caps(q)) for q in SIZES}
        if data != expected:
            raise ValueError('Changed solver settings')
    names = ('settings.json', 'tight_settings.json', 'solutions.zip', 'tight.zip', 'review.zip',
             'waves.zip', 'paper.zip', 'fixed.zip')
    if (folder/'checks.json').exists():
        hashes = read(folder/'checks.json')['sha256']
        if {k: digest(folder/k) for k in names} != hashes:
            raise ValueError('Changed experiment records')
    out, cells, trials, lives = (defaultdict(list) for _ in range(4))
    with ExitStack() as stack:
        archives = {name: stack.enter_context(ZipFile(src/'solutions.zip'))
                    for name, src in [('phase5', REFERENCE), ('phase6', PHASE6)]}
        for name in ('solutions', 'tight', 'waves', 'review', 'paper', 'fixed'):
            path = folder/f'{name}.zip'
            mode = 'x' if name == 'paper' and not path.exists() else 'r'
            archives[name] = stack.enter_context(ZipFile(path, mode, compression=ZIP_DEFLATED))
        for name, source in [('solutions', jobs), ('tight', tight_jobs)]:
            if sorted(archives[name].namelist()) != sorted(key for key, args in source()):
                raise ValueError(f'Incomplete or duplicate {name} trials')
        for n in SIZES:
            for path in paths(n):
                experiment(path, archives, out, cells, trials, lives)
                print(path.stem, len(out['runs']), 'timed results', flush=True)
        if len(archives['paper'].namelist()) != 30 or len(archives['waves'].namelist()) != 30:
            raise ValueError('Missing reference cases')
    aggregate(cells, trials, lives, out)
    for name, rows in out.items():
        fields = dict.fromkeys(k for r in rows for k in r)
        table_csv(folder/f'{name}.csv', [dict(fields, **r) for r in rows])
    times = [r['wall'] for r in out['runs']]
    checks = dict(sha256={k: digest(folder/k) for k in names}, counts={k:len(v) for k,v in out.items()},
                  timings=dict(mean=mean(times), maximum=max(times), over_100ms=sum(t>SECONDS+.1 for t in times)),
                  statuses=Counter(r['status'] for r in out['runs']),
                  max_paper_gap=max(abs(r['gap']) for r in out['paper']),
                  extra=Counter(r['group'] for r in out['supplement']), tolerance=EPS)
    write(folder/'checks.json', checks)
    print(checks)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    verify(parser.parse_args().folder)
