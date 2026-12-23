"""Rebuild the matched development panel, including each independently paid freight run."""
import argparse
from collections import Counter
from pathlib import Path

from models.common.cycle.assignment import input_assignment
from tools.data.build_jakarta_v2 import json_bytes, rows
from . import (audit_fair, audit_panel_acceptance as panel, audit_retained, audit_stable_freight,
               audit_v11, run_v12 as run, v12_search as search)
from .audit_gap import DATA, csv, ledger, matrices, outcome
from .audit_routes import measure
from .audit_stable_freight import seal, table, timings
from .common import EPS
from .gap_panel import ARCHIVE, problem, read, require, route, sha
from .small import no_reissue_ledger
from .stable_seed import identity, signature

# History is visible only to this offline auditor, never to the solver or controller.
HISTORY = {
    'm6_joint_panel_20261218': 'b4e11f1818349d3a17eee5ee21a17ad5213d068940b94b5d30abfa4266b63192',
    'm6_joint_v11_acceptance_20261218': '16da469ca39e2bd7adde3ca662b5e13e4eba14564bc7ab99707d50d3daeb2f53',
    'm6_v11_locked_20261218': '55cd55a5cc3f9773398635aff69ada86866f410f949805c19d7f3ea3fa971487',
    'm6_joint_v10_cached_20261218': '50f249ee985c7af2cba5c0aac93e1bb2afc12f766678c021a64cfba081d350c3',
}


def history():
    tables = []
    for name, code in HISTORY.items():
        folder = ARCHIVE.parent/name
        index = folder/'evidence/files.json'
        path = folder/'audit/runs.csv'
        require(sha(index) == code and sha(path) == read(index)['audit/runs.csv'], name)
        tables.append({(r['arm'], r['key']): r for r in rows(path)})
    require(tuple(map(len, tables)) == (7560, 1960, 1960, 1120), 'Baseline size')
    return tables


def work(t):
    require(all(type(n) is int and n >= 0 for n in t.values()), 'Invalid move count')
    return sum(t.get(k, 0) for k in ('plans', 'alns_tried', 'evaluated'))


def paid_stage(p, j, rec, cfg):
    k, arm = j['key'], rec['arm']
    item = rec['freight']
    full = p.with_options(free_assignment=True, pool_max=p.total, objective='transport')
    r = item['result']
    info = r['info']
    counts = info['dispatch']
    value = measure(full, r, dict(j, cap=j['boxes']))
    price = value['objective']
    require(info['partial_collection'] and info['free_assignment'] and info['seed'] == j['seed']
            and info['objective_mode'] == 'transport' and info['pool_max'] == j['boxes']
            and abs(price-value['transport']) < EPS and abs(info['objective']-price) < EPS
            and item['no_reissue'] == no_reissue_ledger(full, r)
            and identity(r, full) == item['final_id']
            and 0 < item['cpu'] <= item['wall']+.01 and item['wall'] <= rec['wall']
            and 0 < item['search_seconds'] <= info['runtime'] <= item['wall']
            and info['iterations'] == work(counts) and info['evaluations'] == counts['evaluated']
            and (item['cutoff'] or item['search_seconds'] < cfg['freight_seconds']-.15), k)
    if info['method'] == 'stable_freight':
        require(j['orders'] == 50 and j['scenario'] != 'tight', k)
        if not item['cutoff'] and item['wall'] <= cfg['freight_seconds']:
            audit_stable_freight.check_selection(dict(item, arm=arm), j, full,
                                                  dict(cfg, reserve=.15, steps=48, finalists=4), arm)
    else:
        require(info['method'] == 'panel_freight' and (j['orders'] != 50 or j['scenario'] == 'tight')
                and counts.get('layouts', 0) <= 48 and (item['cutoff'] or counts.get('alns_tried') == 48)
                and counts['evaluated'] == sum(counts.get(x, 0) for x in ('projections', 'decodes', 'supply',
                                                                          'direct_decodes')), k)
    return dict(arm=arm, key=k, case=j['case'], scenario=j['scenario'], cap=j['cap'], orders=j['orders'],
                wall=item['wall'], cpu=item['cpu'], iterations=info['iterations'], cost=price,
                cutoff=int(item['cutoff']), late=int(item['wall'] > cfg['freight_seconds']),
                excess=int(info['iterations'] > cfg['freight_iterations']), final_id=item['final_id'],
                home=signature(r['assignment']), work_id=signature([counts, item.get('candidates'), item.get('ranks')]))


def legacy_counts(record):
    """Present both kinds of M6 decodes to the older verifier's single decode column.

    Check the raw counters first. The total number of evaluations, timestamps,
    original evidence and work fingerprints must not change.
    """
    counts = record['counts']
    if 'direct_decodes' not in counts:
        return record
    require(all(type(n) is int and n >= 0 for n in counts.values()), 'Invalid decode count')
    combined = dict(counts, decodes=counts.get('decodes', 0)+counts['direct_decodes'])
    view = dict(record, counts=combined)
    r = record['result']
    if 'dispatch' in r.get('info', {}):
        require(r['info']['dispatch'] == counts, 'Inconsistent raw dispatch counters')
        view['result'] = dict(r, info=dict(r['info'], dispatch=combined))
    return view


def large(p, j, raw, prior):
    """Re-audit the V10/V9 stages, including the actual seeds of both retained maps."""
    core, a, k = raw['core'], raw['arm'], j['key']
    f = raw.get('freight')
    code = signature(f) if f else None
    charge = f['wall'] if f else 0.
    require(charge < core['result']['info']['runtime'] <= core['wall'] <= raw['wall'], k)
    # The envelope measures the entire policy, including post-processing.
    envelope = dict(core, job=j, arm=a, first_sha256=code, first_seconds=charge,
                    cpu=raw['cpu']-(f['cpu'] if f else 0.), wall=raw['wall'])
    view = dict(legacy_counts(envelope), prefix=legacy_counts(core['prefix']))
    if f:
        audit_fair.check_locked(view, j, a, p, f, code)
    else:
        old = prior[a, k]
        reference = dict(final_id=old['v9_id'], objective=old['v9'], prefix_id=old['prefix_id'],
                         evaluations=old['v9_work'])
        view.update(v9=legacy_counts(core['v9']), candidates=[legacy_counts(t) for t in core['candidates']])
        audit_retained.check_joint(view, j, a, p, reference)
    trials, trace = audit_retained.fingerprints(envelope)
    return identity(core['prefix']['result'], p), trace, trials, core['result']['info']['iterations']


def examine(p, j, a, raw, cfg, prior):
    k, policy = j['key'], j['policy']
    r, core = raw['result'], raw['core']
    info = r['info']
    payment = raw.get('freight')
    require(raw['job'] == j and raw['arm'] == a and (payment is not None) == (policy == 'sequential')
            and r['feasible'] and info['seed'] == 42 and info['partial_collection']
            and info['free_assignment'] == (policy == 'joint') and info['pool_max'] == j['cap']
            and info['objective_mode'] == 'total_cost' and info['iterations'] == raw['iterations']
            and 0 < raw['cpu'] <= raw['wall']+.01 and 0 < raw['wall'] <= raw['end']-raw['begin']+.001
            and 0 < raw['search_seconds'] <= raw['wall'] and info['runtime'] <= raw['wall']
            and (raw['cutoff'] or raw['search_seconds'] < cfg['seconds']-cfg['margin']), k)
    first = paid_stage(p, j, raw, cfg) if payment else None
    main = p.with_options(free_assignment=True, pool_max=j['cap'])
    home = payment['result']['assignment'] if payment else input_assignment(p)
    q = main if policy == 'joint' else main.assigned(home)
    require(policy == 'joint' or home == r['assignment'], k)
    amount = first['iterations'] if first else 0
    stage, locked, candidates, slots = '', None, None, 0
    if first and (first['cutoff'] or first['late']):
        stage = 'freight'
    if 'proposal' in core:
        require(policy == 'joint' and core['result'] == r and core['cutoff'] == raw['cutoff'] and
                core['wall'] <= raw['wall'] and core['final_id'] == raw['final_id'], k)
        v, _ = audit_v11.examine(p, j, a, dict(core, job=j, arm=a))
        initial, locked, candidates = v['start_id'], v['locked_start'], v['candidates_id']
        trace, slots, stage = v['work_id'], v['slots'], v['interrupted_stage']
        seed_cut, second_cut = v['seed_cut'], v['locked_seed_cut']
        before = v['before_polish']
        used = v['iterations']
    else:
        base = core['result']
        if 'prefix' in core:
            require(j['orders'] == 50 and j['scenario'] != 'tight' and policy != 'fixed', k)
            initial, trace, candidates, used = large(p, j, raw, prior)
            slots = len(core.get('candidates', []))
            seed_cut, second_cut = 0, 0
        else:
            require(policy != 'joint' and base['assignment'] == home, k)
            initial = audit_v11.verify_seed(q, j, core, home)
            seed_cut, second_cut = int(core['seed']['cutoff']), 0
            require(not payment or not core['initial_work'], k)
            used = amount+work(core['initial_work'])+work(core['counts'])
            trace = signature([core['initial_work'], core['counts'], core['seed']['layout_id'], core['shapes']])
        winner = main.assigned(base['assignment'])
        before = measure(winner, base, j, True)['objective']
        require(abs(raw['before']-before) < EPS and r['assignment'] == base['assignment']
                and info['method'] == r['solver'] == 'v12_'+policy and r['solver_module'] == search.__name__
                and info['dispatch'] == raw['counts'], k)
        price = before
        for m in raw['changes']:
            require(m['objective'] < price-EPS and
                    abs(m['transport']+.28*m['pool']+.10*j['boxes']-m['objective']) < EPS, k)
            price = m['objective']
        require(abs(price-info['objective']) < EPS and
                (raw['changes'] or identity(r, winner) == identity(base, winner)), k)
        used += work(raw['counts'])
        trace = signature([trace, raw['counts'], raw['changes']])
        if not stage and core['cutoff']:
            stage = 'initial' if seed_cut else 'dispatch'
        if not stage and raw['cutoff']:
            stage = 'polish'
    v = measure(q, r, j)
    require(ledger(a, j, r) and identity(r, q) == raw['final_id'] and used == raw['iterations']
            and bool(stage) == raw['cutoff'] and abs(info['objective']-v['objective']) < EPS
            and before+EPS >= v['objective'] and info['evaluations'] <= used
            and (not first or first['wall'] <= raw['search_seconds']), k)
    row = dict(arm=a, key=k, case=j['case'], policy=policy, orders=j['orders'], scenario=j['scenario'],
               pct=j['labels'][0], cap=j['cap'], boxes=j['boxes'], lane=raw['lane'], pid=raw['pid'],
               feasible=1, initial=int(bool(initial)), start_id=initial, locked_start=locked,
               work_id=signature([trace, raw['cache'], first and first['work_id']]),
               candidates_id=candidates, slots=slots, final_id=raw['final_id'], cost=v['objective'],
               before=before, gain=before-v['objective'], assignment=v['assignment'], pool=v['pool'],
               e1=v['e1_km']*j['e1_rate'], e2=v['e2_km']*j['e2_rate'], trucks=v['trucks'], vans=v['vans'],
               first_seconds=first['wall'] if first else 0., first_iterations=amount, iterations=used,
               wall=raw['wall'], cpu=raw['cpu'], start=raw['begin'], end=raw['end'],
               cutoff=int(raw['cutoff']), stage=stage, seed_cut=seed_cut, locked_seed_cut=second_cut,
               late=int(raw['wall'] > j['seconds']), excess=int(used > cfg['iterations']),
               cache_hits=raw['cache'].get('hits', 0), screened=raw['cache'].get('dominated_freight', 0))
    require(abs(row['cost']-row['e1']-row['e2']-.28*row['pool']-.10*j['boxes']) < EPS, k)
    return row, first


def dispatch(root, i, a, group, slow):
    """Verify a single admission decision and three disjoint, overlapping processes."""
    path = run.path_for(root, i)
    wave = read(path)
    readings, results = wave['readings'], wave['results']
    require(wave['arm'] == a and wave['slow'] == slow and readings and
            all(r['cores'] == readings[0]['cores'] for r in readings) and
            not any(run.permit(r, slow) for r in readings[:-1]) and run.permit(readings[-1], slow), path)
    records = []
    for lane, (j, item) in enumerate(zip(group, results, strict=True)):
        f = route(root, a, j)
        rec = read(f)
        require(rec['job'] == j and rec['arm'] == a and rec['lane'] == lane and
                item == dict(run.receipt(rec), sha256=sha(f)) and
                wave['start'] <= rec['begin'] < rec['end'] <= wave['start']+wave['elapsed']+.001, f)
        records.append(rec)
    times = [r['begin'] for r in records]
    spread = max(times)-min(times)
    overlap = min(r['end'] for r in records)-max(times)
    require(len(records) == len({r['pid'] for r in records}) == 3 and spread == wave['spread'], path)
    last = readings[-1]
    row = dict(index=i, arm=a, key=group[0]['key'].rsplit('_', 1)[0], cores=last['cores'], load=last['load'],
               peak=max([wave['load_after']]+[r['load'] for r in readings]), busy=last['busy'], slow=int(slow),
               wait=last['elapsed'], elapsed=wave['elapsed'], spread=spread, overlap=overlap,
               high=int(last['load'] >= last['cores'] or last['busy'] >= 50))
    return records, row, run.slowed(results)


def compare_history(records, refs):
    old, previous, stronger, _ = refs
    for r in records:
        a, k, policy = r['arm'], r['key'], r['policy']
        prev = old[a, k]
        jk = k.rsplit('_', 1)[0]+'_joint'
        if policy == 'joint' and (a, k) in previous:
            prev = previous[a, k]
        baseline, solution = float(prev['cost']), prev['final_id']
        source = 'panel'
        if (a, jk) in previous:
            if policy == 'joint':
                source = 'V11'
            elif policy == 'sequential':
                source = 'locked_sensitivity'
                baseline = float(stronger[a, jk]['control'])
                solution = stronger[a, jk]['final']
        elif policy == 'joint':
            source = 'V10'
        r.update(reference=source, prior_cost=baseline, vs_prior=outcome(r['cost']-baseline),
                 prior_saved=baseline-r['cost'], prior_match=int(solution == r['final_id']),
                 prior_cutoff=int(prev['cutoff']) if source != 'locked_sensitivity' else None,
                 old_same_map=int((a, jk) in previous and
                                                            int(previous[a, jk]['same_map_focus'])))


def tight_panel(index, previous, pairs):
    """Compare both directions with the corresponding V11 direction and the new paid control."""
    for pair in pairs:
        if (pair['scenario'], pair['orders'], pair['policy']) != ('tight', 50, 'joint'):
            continue
        k = pair['key']
        key = k.removesuffix('joint')+'sequential'
        for a in run.ARMS:
            old, current, paid = previous[a, k], index[a, k], index[a, key]
            require(current['batch'] == paid['batch'] and current['reference'] == 'V11', k)
            yield dict(key=k, arm=a, pct=pair['pct'], batch=current['batch'], high=current['high'],
                       load=current['load'], busy=current['busy'], spread=current['spread'],
                       v11_stage=old['interrupted_stage'], v11_cut=int(old['cutoff']),
                       v11_wall=float(old['wall']), v11_cpu=float(old['cpu']), v11_cost=float(old['cost']),
                       stage=current['stage'], cutoff=current['cutoff'], wall=current['wall'], cpu=current['cpu'],
                       cost=current['cost'], prior_match=current['prior_match'], vs_v11=current['vs_prior'],
                       control=paid['cost'], freight=paid['first_seconds'], control_wall=paid['wall'],
                       control_cut=paid['cutoff'], saving=paid['cost']-current['cost'],
                       result=outcome(current['cost']-paid['cost']),
                       same_start=pair['same_start'], same_work=pair['same_work'], same_final=pair['same_final'])


def summarise(cfg, records, inputs, pairs, groups, losses, batches, cross):
    stats = dict(runs=len(records), inputs=len(inputs), pairs=len(pairs), groups=len(batches), history=HISTORY,
                 seconds=timings([r['wall'] for r in records]), iterations=max(r['iterations'] for r in records),
                 max_load=max(w['peak'] for w in batches), max_admitted_load=max(w['load'] for w in batches),
                 maximum_spread=max(w['spread'] for w in batches), min_overlap=min(w['overlap'] for w in batches),
                 waits=sum(w['wait'] for w in batches), high=sum(w['high'] for w in batches),
                 high_tight=sum(w['high'] and w['key'].startswith('tight_') and '_050_' in w['key'] for w in batches),
                 failed_groups=sum(r['pct'] != 0 and not r['passed'] for r in groups),
                 tight50_persistent=sum(t['scenario'] == 'tight' and t['orders'] == 50 for t in losses),
                 persistent=dict(Counter(t['benchmark'] for t in losses)), repeat={}, lanes={})
    for k in ('initial', 'feasible', 'seed_cut', 'locked_seed_cut', 'late', 'cutoff', 'excess'):
        stats[k] = sum(t[k] for t in records)
    for name in run.ORDER:
        sub = [t for t in records if t['policy'] == name]
        block = [t for t in pairs if t['policy'] == name]
        stats['lanes'][name] = dict(Counter(r['lane'] for r in sub))
        stats['repeat'][name] = dict(n=len(block), seconds=timings([r['wall'] for r in sub]),
              cutoff=sum(r['cutoff'] for r in sub), prior=dict(Counter(r['vs_prior'] for r in sub)),
              **{k: sum(t[k] for t in block) for k in block[0] if k.startswith('same_')})
    stats['freight'] = dict(n=len(inputs), seconds=timings([t['wall'] for t in inputs]),
                            iterations=max(t['iterations'] for t in inputs), cap_groups=len(cross),
                            different=sum(not t['same'] for t in cross),
                            **{k: sum(t[k] for t in inputs) for k in ('late', 'cutoff', 'excess')})
    coverage = stats['feasible'] == stats['initial'] == stats['runs']
    budget = not (stats['late'] or stats['excess'] or stats['freight']['late'] or stats['freight']['excess'])
    repeatable = all(all(t['same_'+k] for k in ('start', 'assignment', 'cost', 'final', 'locked_start',
                                                 'freight', 'candidates')) for t in pairs)
    complete = (not stats['cutoff'] and not stats['freight']['cutoff'] and not stats['freight']['different']
                and all(t['same_work'] for t in pairs))
    matched = (stats['maximum_spread'] <= cfg['start_tolerance'] and stats['min_overlap'] > 0 and
               all(t['rotated'] for t in pairs) and all(v == {0: 840, 1: 840, 2: 840} for v in stats['lanes'].values()))
    flags = (coverage, budget, repeatable, not stats['failed_groups'], not stats['tight50_persistent'],
             complete, matched)
    stats['gates'] = dict(zip(cfg['gates'], flags, strict=True))
    stats['accepted'] = all(flags)
    return stats


def replay(root):
    cfg = run.settings()
    require(cfg == read(root/'plan.json') and len(list((root/'dispatch').glob('*.json'))) == 2520
            and len(list(root.glob('*/routes/*.json'))) == 7560, 'Protocol or coverage drift')
    refs = history()
    records, inputs, pairs, comparisons, batches = [], [], [], [], []
    index, by_input = {}, {}
    slow = False
    for i, (arm, group) in enumerate(run.tasks(cfg)):
        actual, wave, slow = dispatch(root, i, arm, group, slow)
        batches.append(wave)
        p = problem(group[0])
        if arm == 'forward' and group[0]['cap'] == group[0]['boxes']:
            matrices(p, rows(DATA/group[0]['file']))
        bucket = {}
        for j, raw in zip(group, actual, strict=True):
            row, f = examine(p, j, arm, raw, cfg, refs[-1])
            row.update(batch=i, high=wave['high'], load=wave['load'], busy=wave['busy'], spread=wave['spread'],
                       first_id=f['final_id'] if f else None)
            records.append(row)
            bucket[j['policy']] = row
            index[arm, j['key']] = row
            if f:
                inputs.append(f)
                by_input.setdefault((j['case'], j['scenario']), []).append(f)
            if arm == 'reverse':
                left = index['forward', j['key']]
                pair = panel.repeat(j, left, row)
                pair.update(same_freight=int(left['first_id'] == row['first_id']),
                            same_locked_start=int(left['locked_start'] == row['locked_start']),
                            same_candidates=int(left['candidates_id'] == row['candidates_id']),
                            rotated=int(left['lane'] != row['lane']))
                pairs.append(pair)
        task = next(t for t in group if t['policy'] == 'joint')
        comparisons.extend(panel.compare(task, bucket['joint'], bucket[b]) for b in ('sequential', 'fixed'))
        if (i+1) % 420 == 0:
            print(i+1, 'matched batches replayed', flush=True)
    require(len(index) == len(records) == 7560 and len(pairs) == 3780 and len(comparisons) == 5040
            and len(inputs) == 2520 and len(by_input) == 315, 'Incomplete comparison')
    compare_history(records, refs)
    cross = []
    for (case, scenario), runs in by_input.items():
        require(len(runs) == len({(t['arm'], t['cap']) for t in runs}) == 8, case)
        c = {k: len({t[k] for t in runs}) for k in ('home', 'final_id', 'work_id', 'cost')}
        cross.append(dict(case=case, scenario=scenario, n=8, same=int(max(c.values()) == 1), **c))
    groups = list(panel.summarize(comparisons))
    require(len([g for g in groups if g['pct'] and g['matched'] == 35]) == 144, 'Incomplete strata')
    losses = list(panel.persistent(comparisons))
    changed = [t for t in pairs if not all(v for k, v in t.items() if k.startswith('same_'))]
    flagged = [t for t in records if t['late'] or t['cutoff'] or t['excess'] or not t['initial']]
    tight = list(tight_panel(index, refs[1], pairs))
    require(len(tight) == 280 and sum(t['v11_cut'] for t in tight) == 6, 'Changed tight 50 panel')
    stats = summarise(cfg, records, inputs, pairs, groups, losses, batches, cross)
    tables = {'runs.csv': csv(records), 'pairs.csv': csv(pairs), 'freight.csv': csv(inputs),
              'inputs.csv': csv(cross), 'comparisons.csv': csv(comparisons), 'groups.csv': csv(groups),
              'batches.csv': csv(batches), 'tight50.csv': csv(tight), 'flagged.csv': table(flagged, records[0]),
              'differences.csv': table(changed, pairs[0]), 'stability.json': json_bytes(stats),
              'persistent.csv': table(losses, dict(comparisons[0], reverse_gap=0, reverse_main='', reverse_changed_orders=0))}
    return tables, stats


def report(root, check=False):
    tables, stats = replay(root)
    modules = ('audit_v12', 'audit_v11', 'audit_panel_acceptance', 'audit_retained', 'audit_fair',
               'audit_stable_freight', 'audit_routes', 'audit_gap', 'audit_vans', 'audit_reuse',
               'verify_strict', 'verify_phase8_caps')
    seal(root, tables, modules, check)
    print(stats['gates'], flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    report(args.root, args.check)
