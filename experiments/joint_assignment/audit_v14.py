"""Independent checks for the V14 development panel, freight sub-budget and terminal reserves."""
import argparse
from collections import defaultdict
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes, rows
from . import (audit_panel_acceptance as panel, audit_v12 as matched, audit_v13 as last,
               run_v12 as protocol, run_v14 as run)
from .audit_gap import DATA, csv, matrices, outcome
from .audit_stable_freight import seal, table
from .gap_panel import ARCHIVE, problem, read, require, sha
from .v13_search import bindings

PREVIOUS = ARCHIVE.parent/'m6_v13_reclaim_20261219'
DELAY = ARCHIVE.parent/'m6_v13_load_20261219'
DIGEST = 'c353ad4396f2fdc1054358701884c104f99980c95491273d721e2e56d2f310d8'
DELAY_DIGEST = 'fb8a4096ed6462148b02606563c97d5dc88bc6f04dccdb60bfef8604c717aa28'
MODULES = ('audit_v14', *last.MODULES)


def verified(root, code, filename):
    index = root/'evidence/files.json'
    path = root/filename
    require(sha(index) == code and sha(path) == read(index)[filename], path)
    return rows(path)


def history():
    before = {(r['arm'], r['key']): r for r in verified(PREVIOUS, DIGEST, 'audit/runs.csv')}
    paid = {(r['arm'], r['key']): r for r in verified(PREVIOUS, DIGEST, 'audit/freight.csv')}
    exceptions = {r['key']: 'freight' for r in verified(PREVIOUS, DIGEST, 'audit/flagged.csv')}
    exceptions.update({r['key']: 'polish' for r in verified(DELAY, DELAY_DIGEST, 'audit/runs.csv')
                       if int(r['cutoff'])})
    require(len(before) == 7560 and len(paid) == 2520 and len(exceptions) == 3 and
            all(not int(v['cutoff']) for (a, _), v in before.items() if a == 'forward'), 'V13 history')
    return before, paid, exceptions


def deadlines(raw, cfg):
    """Derive each actual limit without calling the solver's deadline helpers."""
    job, core, t0 = raw['job'], raw['core'], raw['origin']
    key, plan = job['key'], cfg['reserves']
    require(raw['begin'] <= t0 < raw['end'] and t0+raw['wall'] <= raw['end']+.001
            and 0 < raw['cpu'] <= raw['wall']+.01 and cfg['seconds'] == job['seconds'] == 6
            and cfg['margin'] == plan['export'] == plan['final_only'] == plan['final'] == .15, key)
    end = cfg['seconds']-plan['export']
    prefix = end-plan['final_only']
    stages, refund = [], 0.
    if 'trials' in core:
        options = core['candidates']
        if len(options) == 2:
            a, b = core['v9']['result'], options[0]['result']
            if all(a[k] == b[k] for k in ('assignment', 'e1_trips', 'e2_trips')):
                refund = plan['final']
        lock = prefix-(1+len(options))*plan['final']
        cross = lock-len(options)*plan['locked']
        stages = [('construct', None, prefix-3*plan['final']-2*plan['locked']-plan['partners']-plan['rebuild']),
                  ('rebuild', None, cross-plan['partners']), ('partners', None, cross)]
        for i in range(1, len(options)+1):
            stages.append(('locked', i, lock-(len(options)-i)*plan['locked']+(refund if i == 2 else 0.)))
        passes = [t['slot'] for t in core['trials'] if not t['reused']]
    elif 'proposal' in core:
        stages = [(name, None, prefix-3*plan['final']) for name in ('dispatch', 'proposal', 'locked')
                  if name != 'locked' or core['locked']]
        passes = [None for t in core['candidates'] if not t['reused']]
    else:
        if 'prefix' not in core:
            stages = [('locked', None, prefix-plan['final'])]
        passes = [None]
    require(raw['released'] == refund and passes, key)
    stages.extend(('polish', slot, end-(len(passes)-i)*plan['final']) for i, slot in enumerate(passes, 1))
    previous = t0
    events = []
    for t, (name, slot, limit) in zip(raw['protection'], stages, strict=True):
        require(t['stage'] == name and t['slot'] == slot and abs(t['stop']-t0-limit) < 1e-5
                and previous <= t['begin'] <= t['end'] <= t0+raw['wall']+.001
                and (t['end'] < t['stop'] or t['cutoff']) and (not t['cutoff'] or raw['cutoff']), key)
        previous = t['end']
        nominal = limit-plan['final_only'] if name == 'polish' else limit
        events.append(dict(arm=raw['arm'], key=key, policy=job['policy'], stage=name, slot=slot,
                           start=t['begin']-t0, end=t['end']-t0, limit=limit, duration=t['end']-t['begin'],
                           cutoff=int(t['cutoff']), nominal=nominal, beyond=max(0., t['end']-t0-nominal)))
    return events


def examine(p, j, arm, raw, cfg):
    # Retain the independent M6 route, inventory, choice and charge verifiers.
    with bindings((last, 'trace_stages', deadlines)):
        row, first, spans, choices = last.examine(p, j, arm, raw, cfg)
    k, trace, stats = j['key'], raw['paid_trace'], raw['cache']
    checked, pruned = stats.get('release_checked', 0), stats.get('release_pruned', 0)
    panel = first is not None and (j['orders'] != 50 or j['scenario'] == 'tight')
    require(all(type(v) is int and v >= 0 for v in stats.values()) and pruned <= checked
            and (panel or not checked) and bool(trace) == panel, k)
    row.update(site_hits=stats.get('site_hits', 0), release_checked=checked, release_pruned=pruned,
               max_extension=max(e['beyond'] for e in spans if e['stage'] == 'polish'),
               envelope=raw['end']-raw['begin'])
    if first is not None:
        item = raw['freight']
        counts = item['result']['info']['dispatch']
        names = ('supply', 'trajectory', 'vans') if panel else ()
        elapsed = 0.
        for t, name in zip(trace, names, strict=True):
            require(t['stage'] == name and elapsed <= t['start'] <= t['end'] <= first['wall'], k)
            elapsed = t['end']
        layouts, steps = counts.get('layouts', 0), counts.get('alns_tried', 0)
        complete = (layouts == steps == 48 if panel else len(item['ranks']) == 4 and steps == 192)
        require(checked <= counts.get('supply', 0) and (first['cutoff'] or complete)
                and (not (first['cutoff'] or first['late']) or row['cutoff'])
                and first['wall'] <= spans[0]['start']+.001, k)
        first.update(layouts=layouts, local_steps=steps, quota=int(complete), release_checked=checked,
                     release_pruned=pruned, supply_end=trace[0]['end'] if panel else None,
                     local_start=trace[1]['start'] if panel else None, local_end=elapsed if panel else None)
    return row, first, spans, choices


def replay(root):
    cfg = run.settings()
    require(cfg == read(root/'plan.json') and len(list((root/'dispatch').glob('*.json'))) == 2520
            and len(list(root.glob('*/routes/*.json'))) == 7560, 'Protocol or coverage drift')
    before, freight, focus = history()
    records, inputs, pairs, comparisons, batches, events, candidates = [], [], [], [], [], [], []
    index, by_input, slow = {}, defaultdict(list), False
    for i, (arm, jobs) in enumerate(protocol.tasks(cfg)):
        actual, wave, slow = matched.dispatch(root, i, arm, jobs, slow)
        batches.append(wave)
        p, bucket = problem(jobs[0]), {}
        if arm == 'forward' and jobs[0]['cap'] == jobs[0]['boxes']:
            matrices(p, rows(DATA/jobs[0]['file']))
        for j, raw in zip(jobs, actual, strict=True):
            r, f, spans, choices = examine(p, j, arm, raw, cfg)
            events.extend(spans)
            candidates.extend(choices)
            key = j['key']
            old, full = before[arm, key], before['forward', key]
            delta = float(old['cost'])-r['cost']
            r.update(batch=i, high=wave['high'], load=wave['load'], busy=wave['busy'], spread=wave['spread'],
                     prior_cutoff=int(old['cutoff']), prior_cost=float(old['cost']), prior_saved=delta,
                     vs_prior=outcome(-delta), prior_match=int(r['final_id'] == old['final_id']),
                     full_match=int(r['final_id'] == full['final_id']), full_steps=int(r['iterations'] == int(full['iterations'])),
                     focus=focus.get(key, ''))
            records.append(r)
            bucket[j['policy']] = index[arm, key] = r
            if f:
                ref = freight['forward', key]
                f.update(full_match=int(ref['final_id'] == f['final_id']), full_work=int(ref['work_id'] == f['work_id']),
                         previous_wall=float(freight[arm, key]['wall']), previous_cpu=float(freight[arm, key]['cpu']))
                inputs.append(f)
                by_input[j['case'], j['scenario']].append(f)
            if arm == 'reverse':
                left = index['forward', key]
                pair = panel.repeat(j, left, r)
                pair.update(same_freight=int(left['first_id'] == r['first_id']),
                            same_locked_start=int(left['locked_start'] == r['locked_start']),
                            same_candidates=int(left['candidates_id'] == r['candidates_id']),
                            rotated=int(left['lane'] != r['lane']))
                pairs.append(pair)
        job = next(t for t in jobs if t['policy'] == 'joint')
        comparisons.extend(panel.compare(job, bucket['joint'], bucket[b]) for b in ('sequential', 'fixed'))
        if (i+1) % 420 == 0:
            print(i+1, 'matched batches replayed', flush=True)
    require(len(index) == len(records) == 7560 and len(pairs) == 3780 and len(comparisons) == 5040
            and len(inputs) == 2520 and len(by_input) == 315, 'Incomplete panel')
    cross = []
    for (case, scenario), runs in by_input.items():
        require(len(runs) == len({(t['arm'], t['cap']) for t in runs}) == 8, case)
        fields = {k: len({t[k] for t in runs}) for k in ('home', 'final_id', 'work_id', 'cost')}
        cross.append(dict(case=case, scenario=scenario, n=8, same=int(max(fields.values()) == 1), **fields))
    groups, losses = list(panel.summarize(comparisons)), list(panel.persistent(comparisons))
    require(len([g for g in groups if g['pct'] and g['matched'] == 35]) == 144, 'Missing strata')
    changed = [t for t in pairs if not all(v for k, v in t.items() if k.startswith('same_'))]
    flags = [t for t in records if t['late'] or t['cutoff'] or t['excess'] or not t['initial'] or not t['protected']]
    selected = [t for t in records if t['focus']]
    require(len(selected) == 6, 'Missing V13 exceptions')
    stats = last.summarise(cfg, records, inputs, pairs, groups, losses, batches, cross, events, candidates)
    stats['history'] = {PREVIOUS.name: DIGEST, DELAY.name: DELAY_DIGEST}
    stats['full_matches'] = sum(t['full_match'] for t in records)
    stats['full_steps'] = sum(t['full_steps'] for t in records)
    stats['max_envelope'] = max(t['envelope'] for t in records)
    stats['extensions'] = sum(t['max_extension'] > 0 for t in records)
    stats['freight'].update({k: sum(t[k] for t in inputs) for k in
                             ('quota', 'release_pruned', 'release_checked', 'full_match', 'full_work')})
    checks = [stats['accepted'], all(t['quota'] for t in inputs),
              not any(t['policy'] == 'joint' and t['vs_prior'] == 'loss' for t in records),
              not any(t['result'] == 'loss' for t in comparisons)]
    stats['panel_checks'] = dict(zip(cfg['freeze'][:-1], checks, strict=True))
    tables = {'runs.csv': csv(records), 'pairs.csv': csv(pairs), 'freight.csv': csv(inputs),
              'inputs.csv': csv(cross), 'comparisons.csv': csv(comparisons), 'groups.csv': csv(groups),
              'batches.csv': csv(batches), 'stages.csv': csv(events), 'focus.csv': csv(selected),
              'candidates.csv': csv(candidates), 'flagged.csv': table(flags, records[0]),
              'differences.csv': table(changed, pairs[0]), 'stability.json': json_bytes(stats),
              'persistent.csv': table(losses, dict(comparisons[0], reverse_gap=0, reverse_main='', reverse_changed_orders=0))}
    return tables, stats


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    tables, stats = replay(args.root)
    seal(args.root, tables, MODULES, args.check)
    print(stats['gates'], stats['panel_checks'])
