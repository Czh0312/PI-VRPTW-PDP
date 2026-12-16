"""Matched factor contrasts: never mix budgets or count a missing route as free."""
from collections import defaultdict
from statistics import mean, median

from .common import BOX, EPS, K1, K2, table_csv
from .phase6 import CAPS, POLICIES, RATIOS, SECONDS, SIZES, WASHES, caps


def factor(level):
    if level in WASHES:
        return 'wash'
    if level in RATIOS:
        return 'ratio'
    return level


def anchor(level, pct):
    if level == 'away':
        return pct
    return 100 if level == 'stock' else 60


def benefit(rows, prefix='', suffix=''):
    """Percentage of pooled reference spending saved, not a mean of ratios."""
    if rows:
        a, b = (sum(r[prefix+k+suffix] for r in rows) for k in POLICIES)
        return 100*(1-b/a)


def compare(rows):
    refs = {(r['case'], r['seed'], r['cap_pct']): r for r in rows if r['level'] == 'stock'}
    for r in rows:
        r['factor'] = factor(r['level'])
        r['ref_pct'] = anchor(r['level'], r['cap_pct'])
        ref = refs[r['case'], r['seed'], r['ref_pct']]
        for m in POLICIES:
            r['ref_'+m] = ref[m]
            r[m+'_change'] = r[m]-ref[m] if r[m] is not None and ref[m] is not None else None
        r['gain_change'] = (r['saving']-ref['saving'] if r['saving'] is not None
                            and ref['saving'] is not None else None)
        r['first_changed'] = ref['sequential_map'] != r['sequential_map']
        if r['level'] == 'stock' and r['first_changed']:
            raise ValueError('The cap must not influence the first-stage map')


def summarize(rows):
    head = rows[0]
    out = {k: head[k] for k in ('size', 'factor', 'level', 'cap_pct', 'cap', 'wash_min', 'ratio', 'colocated', 'ref_pct')}
    both = [r for r in rows if r['saving'] is not None]
    paired = [r for r in both if r['gain_change'] is not None]
    stable = [r for r in paired if not r['first_changed']]
    frozen = [r for r in rows if all(r[m+'_frozen_cost'] is not None for m in POLICIES)]
    omit = [benefit([r for r in both if r['case'] != c]) for c in {r['case'] for r in both}]
    omit = [v for v in omit if v is not None]
    seeds = [benefit([r for r in both if r['seed'] == s]) for s in {r['seed'] for r in both}]
    wins, losses = (sum(sgn*r['saving'] > EPS for r in both) for sgn in (1, -1))
    ref_gain = benefit(paired, 'ref_')
    out.update(attempts=len(rows), complete=len(both), matched=len(paired),
               gain_pct=benefit(both), median_pct=median(r['saving_pct'] for r in both) if both else None,
               ref_gain_pct=ref_gain, shift_pp=benefit(paired)-ref_gain if paired else None,
               change_yuan=mean(r['gain_change'] for r in paired) if paired else None,
               wins=wins, ties=len(both)-wins-losses, losses=losses,
               changed=sum(r['moved'] > 0 for r in both),
               changed_wins=sum(r['moved'] > 0 and r['saving'] > EPS for r in both),
               different_first=sum(r['first_changed'] for r in paired),
               unchanged_first_pairs=len(stable),
               unchanged_first_shift_pp=benefit(stable)-benefit(stable, 'ref_') if stable else None,
               first_zero_evaluations=sum(r['first_supply'] == 0 for r in rows),
               min_seed_pct=min(seeds, default=None), max_seed_pct=max(seeds, default=None),
               leave_one_out_min=min(omit, default=None), leave_one_out_max=max(omit, default=None),
               frozen_pairs=len(frozen), frozen_gain_pct=benefit(frozen, suffix='_frozen_cost'),
               closed=sum(abs(r['joint']-r['lower']) <= EPS for r in both),
               within_100ms_pct=benefit([r for r in both if max(r[m+'_wall'] for m in POLICIES) <= SECONDS+.1]))
    for m in POLICIES:
        out[m+'_found'] = sum(r[m] is not None for r in rows)
        out[m+'_frozen_valid'] = sum(r[m+'_frozen_cost'] is not None for r in rows)
        for suffix in ('', '_pool', '_sites', '_trips', '_colocated', '_e1', '_e2'):
            k = m+suffix
            out[k] = mean(r[k] for r in both) if both else None
        out[m+'_e1_km'] = out[m+'_e1']/head['e1_rate'] if both else None
        out[m+'_e2_km'] = out[m+'_e2']/head['e2_rate'] if both else None
    for suffix, label, rate in [('', 'saving', 1), ('_e1', 'e1_saving', 1),
                                ('_e2', 'e2_saving', 1), ('_pool', 'box_saving', BOX)]:
        out[label] = rate*(out['sequential'+suffix]-out['joint'+suffix]) if both else None
    return out


def panels(n):
    for pct in sorted((*CAPS, *caps(n, 'stock')), reverse=True):
        yield 'stock', pct, 'stock', pct
    for level, value in sorted({'stock': 15, **WASHES}.items(), key=lambda x: x[1]):
        yield 'wash', value, level, 60
    for level, value in sorted({'stock': K1/K2, **RATIOS}.items(), key=lambda x: x[1]):
        yield 'ratio', value, level, 60
    for pct in CAPS:
        for level in ('stock', 'away'):
            yield 'colocation', 'with' if level == 'stock' else 'without', level, pct


def check_catalog(catalog):
    # For one finite library, these are nested domains or cost increases.
    # Independent time-limited runs do not have to be monotone.
    names = {r['case'] for r in catalog}
    for name in names:
        block = {(r['level'], r['cap_pct']): r for r in catalog if r['case'] == name}
        n = next(iter(block.values()))['size']
        last = {}
        for group, _, level, pct in panels(n):
            k = group if group != 'colocation' else (group, pct)
            cost = block[level, pct]['joint']
            value = float('inf') if cost is None else cost
            if value+EPS < last.get(k, 0):
                raise ValueError(f'Cost decreased on a restricted common library: {name}/{level}/{pct}')
            last[k] = value


def balanced_panel(rows, variable, points):
    """Keep the same (case, seed) set across a factor, including its rerun."""
    blocks = defaultdict(dict)
    for r in rows:
        key = r['level'], r['cap_pct']
        if key in points:
            block = blocks[r['case'], r['seed']]
            if key in block:
                raise ValueError('Duplicate sensitivity observation')
            block[key] = r
    complete = {k: b for k, b in blocks.items()
                if b.keys() == set(points) and all(r['saving'] is not None for r in b.values())}
    groups = {
        'complete': complete,
        'within_100ms': {k: b for k, b in complete.items()
                         if all(r[m+'_wall'] <= SECONDS+.1 for r in b.values() for m in POLICIES)},
        'supply_evaluated': {k: b for k, b in complete.items() if all(r['first_supply'] for r in b.values())},
    }
    if variable == 'wash':
        groups['unchanged_first'] = {k: b for k, b in complete.items()
                                     if len({r['sequential_map'] for r in b.values()}) == 1}
    for name, subset in groups.items():
        for level, pct in points:
            selection = [b[level, pct] for b in subset.values()]
            yield dict(size=rows[0]['size'], variable=variable, sample=name, level=level, cap_pct=pct,
                       pairs=len(subset), cases=len({case for case, _ in subset}), gain_pct=benefit(selection),
                       members='|'.join(f'{c}_{s}' for c, s in sorted(subset)))


def tables(folder, rows, catalog):
    compare(rows)
    check_catalog(catalog)
    cells, cases, pools, seeds = defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list)
    for r in rows:
        key = r['size'], r['level'], r['cap_pct']
        cells[key].append(r)
        cases[(r['case'],) + key].append(r)
        seeds[(r['seed'],) + key].append(r)
    for r in catalog:
        pools[r['size'], r['level'], r['cap_pct']].append(r)
    summary = {}
    for key, group in cells.items():
        complete_pool = [r for r in pools[key] if r['saving_pct'] is not None]
        summary[key] = dict(**summarize(group), library_cases=len(complete_pool), library_gain_pct=benefit(complete_pool))
    contrasts, balanced = [], []
    for size in SIZES:
        factors = defaultdict(list)
        for variable, value, level, pct in panels(size):
            row = summary[size, level, pct]
            contrasts.append(dict(variable=variable, setting=value, **row))
            factors[variable].append((level, pct))
        sample = [r for r in rows if r['size'] == size]
        for variable, points in factors.items():
            if variable != 'stock':
                points.append(('repeat', 60))
            balanced.extend(balanced_panel(sample, variable, points))
    by_case = [dict(case=key[0], **summarize(group)) for key, group in cases.items()]
    by_seed = [dict(seed=key[0], **summarize(group)) for key, group in seeds.items()]
    for name, values in [('paired', rows), ('summary', list(summary.values())), ('cases', by_case),
                         ('seeds', by_seed), ('panels', contrasts), ('library', catalog), ('balanced', balanced)]:
        table_csv(folder/f'{name}.csv', values)
