"""Independent replay of V13, including deadlines, all finalists and their actual winner."""
import argparse
from collections import Counter
from math import inf
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import (audit_panel_acceptance as panel, audit_retained, audit_v12 as last,
               run_v12 as protocol, run_v13 as run, v13_search as search)
from .audit_gap import DATA, csv, ledger, matrices, outcome
from .audit_routes import measure
from .audit_stable_freight import seal, table, timings
from .common import EPS
from .gap_panel import ARCHIVE, problem, read, require, sha
from .stable_seed import identity, signature

PREVIOUS = ARCHIVE.parent/'m6_v12_fair_20261218'
DIGEST = '08eff97d59cb814977b29cdb839cea11f7b1f2bf901f5c8c32c63f403a21234e'
MODULES = ('audit_v13', 'audit_v12', 'audit_v11', 'audit_panel_acceptance', 'audit_retained', 'audit_repair',
           'audit_fair', 'audit_stable_freight', 'audit_routes', 'audit_gap', 'audit_vans', 'audit_reuse',
           'verify_strict', 'verify_phase8_caps')


def history():
    index = PREVIOUS/'evidence/files.json'
    require(sha(index) == DIGEST, 'V12 evidence')
    manifest = read(index)

    def verified(name):
        path = PREVIOUS/'audit'/(name+'.csv')
        require(sha(path) == manifest['audit/'+path.name], name)
        return rows(path)

    previous = {(r['arm'], r['key']): r for r in verified('runs')}
    focus = {r['key']: 'V12 cutoff' for r in verified('flagged')}
    focus.update({r['key']: 'V12 loss' for r in verified('persistent')})
    focus.update({r['key']: 'V11 cutoff' for r in verified('tight50') if int(r['v11_cut'])})
    require(len(previous) == 7560 and len(focus) == 11, 'History coverage')
    return previous, focus


def trace_stages(raw, cfg):
    """Reconstruct every deadline from the plan and the number of distinct schedules."""
    j, core, start = raw['job'], raw['core'], raw['origin']
    k, plan = j['key'], cfg['reserves']
    end = cfg['seconds']-cfg['margin']
    require(plan['export'] == cfg['margin'] == .3 and raw['begin'] <= start < raw['end'] and
            start+raw['wall'] <= raw['end']+.001 and 0 < raw['cpu'] <= raw['wall']+.01, k)
    want = []
    released = 0.
    if cfg.get('release_duplicate') and 'trials' in core and len(core['candidates']) == 2:
        x, y = core['v9']['result'], core['candidates'][0]['result']
        if (x['assignment'], x['e1_trips'], x['e2_trips']) == (y['assignment'], y['e1_trips'], y['e2_trips']):
            released = plan['final']
    require(('released' in raw) == bool(cfg.get('release_duplicate')) and raw.get('released', 0.) == released, k)
    if 'trials' in core:
        n = len(core['candidates'])
        locks = end-(n+1)*plan['final']
        partners = locks-n*plan['locked']
        first = end-3*plan['final']-2*plan['locked']-plan['partners']-plan['rebuild']
        want.extend([('construct', None, first), ('rebuild', None, partners-plan['partners']),
                     ('partners', None, partners)])
        want.extend(('locked', i, locks-(n-i)*plan['locked']+(released if i == 2 else 0.)) for i in range(1, n+1))
        slots = [t['slot'] for t in core['trials'] if not t['reused']]
    elif 'proposal' in core:
        want.extend((s, None, end-3*plan['final']) for s in ('dispatch', 'proposal'))
        if core['locked']:
            want.append(('locked', None, end-3*plan['final']))
        slots = [None for t in core['candidates'] if not t['reused']]
    else:
        if 'prefix' not in core:
            want.append(('locked', None, end-plan['final']))
        slots = [None]
    want.extend(('polish', slot, end-(len(slots)-i)*plan['final']) for i, slot in enumerate(slots, 1))
    prev = start
    events = []
    for t, (name, slot, deadline) in zip(raw['protection'], want, strict=True):
        require(t['stage'] == name and t['slot'] == slot and abs(t['stop']-start-deadline) < 1e-5
                and prev <= t['begin'] <= t['end'] <= start+raw['wall']+.001
                and (t['end'] < t['stop'] or t['cutoff']) and (not t['cutoff'] or raw['cutoff']), k)
        prev = t['end']
        events.append(dict(arm=raw['arm'], key=k, policy=j['policy'], stage=name, slot=slot,
                           start=t['begin']-start, end=t['end']-start, limit=deadline,
                           duration=t['end']-t['begin'], cutoff=int(t['cutoff'])))
    return events


def retained_work(p, j, raw):
    """Reconstruct both seed ranks from the unfiltered V10 list. Reprice every checkpoint."""
    core, k = raw['core'], j['key']
    pre, free = core['prefix'], core['v9']
    base = pre['result']
    first = measure(p, base, j, True)['objective']
    n = audit_retained.work(last.legacy_counts(pre)['counts'], k, audit_retained.TERMS[:4]+('supply_checks',))
    require(pre['history'] and abs(audit_retained.replay_moves(pre['history'], 0, inf, pre['elapsed'], k)-first) < EPS
            and abs(first-base['info']['objective']) < EPS and n == base['info']['iterations']
            and (raw['cutoff'] or not (pre['cutoff'] or free['cutoff'])), k)
    work = Counter(pre['counts'])
    audit_retained.milestones(last.legacy_counts(free), j, p, base, pre['elapsed'], n, False)
    work.update(free['counts'])
    elapsed = free['elapsed']
    seeds = audit_retained.expected_seeds(pre['ranked'], p, k)
    require(len(seeds) == len(core['candidates']) and (raw['cutoff'] or len(seeds) == 2), k)
    for i, (seed, trial) in enumerate(zip(seeds, core['candidates'], strict=True), 1):
        fixed = p.assigned(seed['assignment'])
        x = trial['seed']
        price = measure(fixed, x, j, True)['objective']
        require(trial['slot'] == i and trial['source'] == seed['source'] and trial['rank'] == seed['rank']
                and x['assignment'] == seed['assignment'] and identity(x, fixed) == seed['token']
                and abs(price-seed['cost']) < EPS and abs(price-x['info']['objective']) < EPS
                and (raw['cutoff'] or not trial['cutoff']), k)
        audit_retained.milestones(last.legacy_counts(trial), j, fixed, x, elapsed, work['evaluated'], True)
        work.update(trial['counts'])
        elapsed = trial['elapsed']
    require(elapsed <= raw['search_seconds'], k)
    return work


def final_options(p, j, raw, work):
    """Only an identical physical schedule can reuse a previous V13 final pass."""
    k, c = j['key'], raw['core']
    seen = {}
    for i, (option, trial) in enumerate(zip([c['v9'], *c['candidates']], c['trials'], strict=True)):
        x = option['result']
        y = trial['after'] or x
        fixed = p.assigned(x['assignment'])
        token = identity(x, p)
        new = identity(y, p)
        price = option['objective']
        require(trial['slot'] == i and abs(price-trial['before']) < EPS
                and x['assignment'] == y['assignment'] and trial['reused'] == (token in seen)
                and bool(trial['changes']) == bool(trial['after']), k)
        if trial['reused']:
            require(not trial['counts'] and seen[token] == (new, trial['changes']), k)
        else:
            work.update(trial['counts'])
            require(all(type(v) is int and v >= 0 for v in trial['counts'].values()), k)
        for m in trial['changes']:
            require(m['objective'] < price-EPS and abs(m['transport']+.28*m['pool']+.10*j['boxes']-m['objective']) < EPS, k)
            price = m['objective']
        require(abs(trial['cost']-price) < EPS and
                (not trial['after'] or abs(measure(fixed, y, j, True)['objective']-price) < EPS), k)
        seen[token] = new, trial['changes']
    ranked = sorted(c['trials'], key=lambda t: (t['before'], t['slot']))
    winner = ranked[0]
    for t in ranked[1:]:
        if t['cost'] < winner['cost']-EPS:
            winner = t
    r = raw['result']
    source = [c['v9'], *c['candidates']][winner['slot']]['result']
    require(c['selected'] == winner['slot'] and identity(winner['after'] or source, p) == identity(r, p)
            and abs(winner['cost']-r['info']['objective']) < EPS, k)
    return ranked[0]['before']


def large(p, j, arm, raw, cfg):
    main = p.with_options(free_assignment=True, pool_max=j['cap'])
    k, core, r = j['key'], raw['core'], raw['result']
    info = r['info']
    require(raw['job'] == j and raw['arm'] == arm and 'freight' not in raw and r['feasible']
            and r['solver'] == info['method'] == 'joint_v13' and r['solver_module'] == search.__name__
            and info['seed'] == j['seed'] == cfg['seed'] and info['partial_collection'] and info['free_assignment']
            and info['objective_mode'] == 'total_cost' and info['pool_max'] == j['cap']
            and 0 < raw['search_seconds'] <= info['runtime'] <= raw['wall']
            and (raw['cutoff'] or raw['search_seconds'] < cfg['seconds']-cfg['margin']), k)
    work = retained_work(main, j, raw)
    before = final_options(main, j, raw, work)
    v = measure(main, r, j)
    require(ledger(arm, j, r) and identity(r, main) == raw['final_id']
            and work == Counter(info['dispatch']) and work['evaluated'] == info['evaluations']
            and last.work(work) == info['iterations'] == raw['iterations']
            and abs(v['objective']-info['objective']) < EPS and before+EPS >= v['objective']
            and abs(v['objective']-v['e1_km']*j['e1_rate']-v['e2_km']*j['e2_rate']-.28*v['pool']-.10*j['boxes']) < EPS, k)
    candidates, trace = audit_retained.fingerprints(dict(core, job=j))
    trials = core['trials']
    cut = next((e['stage'] for e in raw['protection'] if e['cutoff']), 'selection' if raw['cutoff'] else '')
    return dict(arm=arm, key=k, case=j['case'], policy=j['policy'], orders=j['orders'], scenario=j['scenario'],
                pct=j['labels'][0], cap=j['cap'], boxes=j['boxes'], lane=raw['lane'], pid=raw['pid'],
                feasible=1, initial=1, start_id=identity(core['prefix']['result'], main),
                locked_start=signature([identity(t['seed'], main) for t in core['candidates']]),
                work_id=signature([trace, raw['cache'], [t['counts'] for t in trials]]),
                candidates_id=signature([candidates, trials]), slots=len(core['candidates']), final_id=raw['final_id'],
                cost=v['objective'], before=before, gain=before-v['objective'], assignment=v['assignment'], pool=v['pool'],
                e1=v['e1_km']*j['e1_rate'], e2=v['e2_km']*j['e2_rate'], trucks=v['trucks'], vans=v['vans'],
                first_seconds=0., first_iterations=0, iterations=raw['iterations'], wall=raw['wall'], cpu=raw['cpu'],
                start=raw['begin'], end=raw['end'], cutoff=int(raw['cutoff']), stage=cut,
                seed_cut=int(core['prefix']['cutoff']), locked_seed_cut=0,
                late=int(raw['wall'] > j['seconds']), excess=int(raw['iterations'] > cfg['iterations']),
                cache_hits=raw['cache'].get('hits', 0), screened=raw['cache'].get('dominated_freight', 0)), None


def candidate_rows(p, raw):
    j, core = raw['job'], raw['core']
    if j['policy'] != 'joint':
        return
    if 'trials' in core:
        items = [(t, seed['result'], t['before'], ('incumbent' if not i else 'retained'), t['slot'] == core['selected'])
                 for i, (t, seed) in enumerate(zip(core['trials'], [core['v9'], *core['candidates']], strict=True))]
    else:
        items = [(t, t['before'], t['initial'], t['source'], t['source'] == core['source']) for t in core['candidates']]
    first = min(range(len(items)), key=lambda i: items[i][2])
    for i, (t, before, price, source, selected) in enumerate(items):
        after = t['after'] or before
        yield dict(arm=raw['arm'], key=j['key'], scenario=j['scenario'], orders=j['orders'], pct=j['labels'][0],
                   slot=t['slot'], source=source, initial=price, cost=t['cost'], gain=price-t['cost'],
                   stages='|'.join(m['stage'] for m in t['changes']), home=signature(before['assignment']),
                   before=identity(before, p), after=identity(after, p), cached=int(t['reused']),
                   early=int(i == first), selected=int(selected))


def examine(p, j, arm, raw, cfg):
    events = trace_stages(raw, cfg)
    special = j['orders'] == 50 and j['scenario'] != 'tight' and j['policy'] == 'joint'
    require(special == ('trials' in raw['core']), j['key'])
    # The historical verifiers enforce their own deadline as well as the recorded budget.
    with search.bindings((search.joint, 'MARGIN', cfg['margin']), (search.retained, 'MARGIN', cfg['margin']),
                         (search.repair_search, 'MARGIN', cfg['margin']+cfg['reserves']['final'])):
        if special:
            row, first = large(p, j, arm, raw, cfg)
        else:
            row, first = last.examine(p, j, arm, raw, cfg, {})
    finalists = list(candidate_rows(p, raw))
    passes = [t for t in events if t['stage'] == 'polish']
    partners = [t for t in events if t['stage'] == 'partners']
    done = sum(not t['cutoff'] for t in passes)
    early, selected = row['cost'], None
    if j['policy'] == 'joint':
        require(len(passes) == sum(1-t['cached'] for t in finalists) and
                sum(t['selected'] for t in finalists) == sum(t['early'] for t in finalists) == 1, j['key'])
        early = next(t['cost'] for t in finalists if t['early'])
        choice = next(t for t in finalists if t['selected'])
        selected = choice['slot']
        require(choice['after'] == row['final_id'] and abs(choice['cost']-row['cost']) < EPS
                and row['cost'] <= min(t['cost'] for t in finalists)+EPS, j['key'])
    core = raw['core']
    partner_work = core['v9']['counts'].get('partner_trials', 0) if special else 0
    partner_gain = core['v9']['stages'][-2]['objective']-core['v9']['objective'] if special else 0.
    require(len(partners) == int(special) and partner_gain >= -EPS and
            (partner_work or partner_gain <= EPS), j['key'])
    complete = (bool(passes) and done == len(passes) and
                (not special or (partner_work > 0 and not partners[0]['cutoff'] and len(finalists) == 3)))
    # trace_stages already normalizes both endpoints against the solve origin.
    export = raw['wall']-events[-1]['end']
    require(0 <= export < raw['wall'] and abs(export-(raw['wall']+raw['origin']-
            raw['protection'][-1]['end'])) < 1e-6, j['key'])
    row.update(first_id=first['final_id'] if first else None, finalists=len(finalists),
               selected=selected, early_cost=early, extra_gain=early-row['cost'], passes=len(passes),
               finished=done, partner_trials=partner_work, partner_gain=partner_gain,
               protected=int(complete), export=export,
               released=raw.get('released', 0.), warm_hits=raw['cache'].get('warm_hits', 0),
               warm_misses=raw['cache'].get('warm_misses', 0))
    return row, first, events, finalists


def summarise(cfg, records, inputs, pairs, groups, losses, batches, cross, events, candidates):
    stats = last.summarise(dict(cfg, gates=cfg['gates'][:-2]), records, inputs, pairs, groups, losses, batches, cross)
    stats['history'] = {PREVIOUS.name: DIGEST}
    stats['finalists'] = dict(total=len(candidates), reused=sum(t['cached'] for t in candidates),
                              improved=sum(t['gain'] > EPS for t in candidates),
                              new_winner=sum(r['extra_gain'] > EPS for r in records), stages={})
    for name in ('construct', 'rebuild', 'partners', 'locked', 'dispatch', 'proposal', 'polish'):
        s = [t for t in events if t['stage'] == name]
        stats['finalists']['stages'][name] = dict(seconds=timings([t['duration'] for t in s]),
                                                 cutoff=sum(t['cutoff'] for t in s))
    stats['export'] = timings([r['export'] for r in records])
    stats['released'] = sum(bool(r['released']) for r in records)
    stats['gates'][cfg['gates'][-2]] = all(r['protected'] for r in records)
    stats['gates'][cfg['gates'][-1]] = not losses
    stats['accepted'] = all(stats['gates'].values())
    return stats


def replay(root):
    if read(root/'plan.json').get('release_duplicate'):
        from . import v13_reclaim
        cfg = v13_reclaim.settings()
    else:
        cfg = run.settings()
    require(cfg == read(root/'plan.json') and len(list((root/'dispatch').glob('*.json'))) == 2520
            and len(list(root.glob('*/routes/*.json'))) == 7560, 'Protocol or coverage drift')
    refs, focus = history()
    records, inputs, pairs, comparisons, batches, events, candidates = [], [], [], [], [], [], []
    index, by_input = {}, {}
    slow = False
    for i, (arm, group) in enumerate(protocol.tasks(cfg)):
        actual, wave, slow = last.dispatch(root, i, arm, group, slow)
        batches.append(wave)
        p = problem(group[0])
        if arm == 'forward' and group[0]['cap'] == group[0]['boxes']:
            matrices(p, rows(DATA/group[0]['file']))
        bucket = {}
        for j, raw in zip(group, actual, strict=True):
            row, f, spans, finalists = examine(p, j, arm, raw, cfg)
            events.extend(spans)
            candidates.extend(finalists)
            prior = refs[arm, j['key']]
            delta = float(prior['cost'])-row['cost']
            row.update(batch=i, high=wave['high'], load=wave['load'], busy=wave['busy'], spread=wave['spread'],
                       prior_cutoff=int(prior['cutoff']), prior_cost=float(prior['cost']), prior_saved=delta,
                       vs_prior=outcome(-delta), prior_match=int(row['final_id'] == prior['final_id']),
                       old_same_map=int(prior['old_same_map']), focus=focus.get(j['key'], ''))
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
    cross = []
    for (case, scenario), runs in by_input.items():
        require(len(runs) == len({(t['arm'], t['cap']) for t in runs}) == 8, case)
        fields = {k: len({t[k] for t in runs}) for k in ('home', 'final_id', 'work_id', 'cost')}
        cross.append(dict(case=case, scenario=scenario, n=8, same=int(max(fields.values()) == 1), **fields))
    groups = list(panel.summarize(comparisons))
    require(len([g for g in groups if g['pct'] and g['matched'] == 35]) == 144, 'Incomplete strata')
    losses = list(panel.persistent(comparisons))
    changed = [t for t in pairs if not all(v for k, v in t.items() if k.startswith('same_'))]
    flagged = [t for t in records if t['late'] or t['cutoff'] or t['excess'] or not t['initial'] or not t['protected']]
    selected = [t for t in records if t['focus']]
    require(len(selected) == 22, 'Missing old exceptions')
    stats = summarise(cfg, records, inputs, pairs, groups, losses, batches, cross, events, candidates)
    tables = {'runs.csv': csv(records), 'pairs.csv': csv(pairs), 'freight.csv': csv(inputs),
              'inputs.csv': csv(cross), 'comparisons.csv': csv(comparisons), 'groups.csv': csv(groups),
              'batches.csv': csv(batches), 'stages.csv': csv(events), 'focus.csv': csv(selected),
              'candidates.csv': csv(candidates), 'flagged.csv': table(flagged, records[0]),
              'differences.csv': table(changed, pairs[0]), 'stability.json': json_bytes(stats),
              'persistent.csv': table(losses, dict(comparisons[0], reverse_gap=0, reverse_main='', reverse_changed_orders=0))}
    return tables, stats


def report(root, check=False):
    tables, stats = replay(root)
    seal(root, tables, MODULES, check)
    print(stats['gates'], flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    report(args.root, args.check)
