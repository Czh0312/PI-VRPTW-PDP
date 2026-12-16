"""Untimed counterfactuals on a frozen timetable and a common library of schedules."""
import argparse
from collections import Counter
import json
from math import isclose
from pathlib import Path
from statistics import fmean

from tools.data.build_jakarta_v2 import rows, json_bytes
from .common import EPS
from .phase8_cap_analysis import aggregate, compared, groups, partitions
from .phase8_sensitivity import BASE, PAIRS, RATIOS, TIGHT, WASHES, configure, load, require, sha
from .verify_phase6 import physical_plan, reprice
from .verify_phase8_sensitivity import csv, output_files, read


def catalog(p, cap, candidates):
    """Select transport-first with all boxes available, then apply the target cap."""
    def freight(item):
        return item['km1']*p.distance_cost['e1'] + item['km2']*p.distance_cost['e2']
    minimum = min((freight(item) for item in candidates), default=None)
    best = {x['mapping'] for x in candidates if freight(x)<=minimum+EPS}
    usable = [x for x in candidates if x['pool']<=cap]
    joint = min(usable,key=lambda x:x['cost'],default={})
    sequential = min((x for x in usable if x['mapping'] in best),key=lambda x:x['cost'],default={})
    comparison = compared(dict(objective=sequential.get('cost')),dict(objective=joint.get('cost')))
    require(comparison['result']!='loss', 'Library nesting')
    return dict(size=len(candidates), admissible=len(usable), first_maps=len(best),
                first_transport=minimum, left_source=sequential.get('source'),right_source=joint.get('source'),
                **comparison)


def counterfactuals(folder):
    data = rows(folder/'audit/runs.csv')
    hashes = read(folder/'audit/sources.json')
    spec = read(folder/'plan.json')
    files = {r['case']:r['file'] for r in spec['controls']}
    fixed, library = [], []
    for (tags, block) in partitions([x for x in data if int(x['pct']) in TIGHT and
                                    x['scenario'] not in ('repeat','relocate')], ('case','hub','orders','pct','cap')):
        p = load(PAIRS/files[tags['case']]).with_options(free_assignment=True)
        cap = int(tags['cap'])
        recorded = {(r['scenario'],r['policy']):r for r in block}

        def get(level, rel):
            source, base = ('caps_final',BASE) if level=='base' else ('new',folder)
            path = base/rel
            require(sha(path)==hashes[source+'/'+rel], path)
            sol = read(path)['result']
            return physical_plan(sol) if sol and sol['feasible'] else None

        for factor, levels in (('wash',('base',*WASHES)),('ratio',('base',*RATIOS))):
            schedules, original = {}, {}
            for level in levels:
                names = [(m, 'routes/'+recorded[level,m]['key']+'.json') for m in ('fixed','sequential','joint')]
                names.append(('transport','transport/'+level+'_'+tags['case']+'.json'))
                for method, name in names:
                    item = get(level,name)
                    if not item:
                        continue
                    k = json.dumps(item,sort_keys=True)
                    schedules.setdefault(k,(name,item))
                    if level=='base' and method!='transport':
                        original[method]=k
            for level in levels:
                # Discard old claimed pool, objective and price. Replay the identical trips on the new clock.
                q = configure(p,level)
                priced = {}
                for key,(name,schedule) in schedules.items():
                    value = reprice(q,schedule)
                    if value:
                        priced[key] = dict(value,source=name)
                tag = dict(**tags, factor=factor, scenario=level)
                library.append(dict(**tag, timetables=len(schedules),**catalog(q,cap,list(priced.values()))))
                for method in ('fixed','sequential','joint'):
                    baseline = recorded['base',method]
                    target = recorded[level,method]
                    frozen = priced.get(original.get(method))
                    reason = ('no_base' if method not in original else 'terminal_dirty' if not frozen else
                              'over_cap' if frozen['pool']>cap else 'feasible')
                    valid = reason=='feasible'
                    if level=='base' and method in original:
                        require(valid and frozen['pool']==int(baseline['pool'])
                                and isclose(frozen['cost'],float(baseline['objective']),abs_tol=EPS),tags)
                    if factor=='ratio' and method in original:
                        require(valid and frozen['pool']==int(baseline['pool']),tags)
                    fixed.append(dict(**tag,policy=method,base_pool=baseline['pool'],base_cost=baseline['objective'],
                                      reason=reason,required=frozen['pool'] if frozen else None,
                                      excess=max(0,frozen['pool']-cap) if frozen else None,
                                      frozen_cost=frozen['cost'] if valid else None,solved=target['objective'],
                                      same_assignment=bool(baseline['assignment']) and
                                      baseline['assignment']==target['assignment']))
    require(len(fixed)==720 and len(library)==240,'Missing counterfactuals')
    return fixed, library


def fixed_summary(frozen):
    for keys, block in partitions(frozen, ('factor','scenario','policy','pct')):
        for field, value, subset in groups(block):
            ok = [r for r in subset if r['reason']=='feasible']
            before = [r for r in ok if r['solved']]
            demand = [r['required'] for r in subset if r['required'] is not None]
            yield dict(**keys,group=field,value=value,n=len(subset),feasible=len(ok),
                       over_cap=sum(r['reason']=='over_cap' for r in subset),
                       dirty=sum(r['reason']=='terminal_dirty' for r in subset),
                       missing=sum(r['reason']=='no_base' for r in subset),
                       min_required=min(demand,default=None),max_required=max(demand,default=None),
                       avg_required=fmean(demand) if demand else None,
                       unchanged=sum(r['same_assignment'] for r in subset),
                       common=len(before),cheaper_frozen=sum(r['frozen_cost']+EPS<float(r['solved']) for r in before),
                       reopt_gain=fmean(r['frozen_cost']-float(r['solved']) for r in before) if before else None)


def fixed_pairs(frozen):
    for tags, block in partitions(frozen, ('factor','scenario','case','hub','orders','cap','pct')):
        plans = {r['policy']:dict(objective=r['frozen_cost']) for r in block}
        yield dict(**tags,**compared(plans['sequential'],plans['joint']))


def tables(folder):
    fixed, lib = counterfactuals(folder)
    pairs = list(fixed_pairs(fixed))
    keys = ('factor','scenario','pct')
    return {'frozen.csv':csv(fixed),'frozen_summary.csv':csv(list(fixed_summary(fixed))),
            'frozen_pairs.csv':csv(pairs),'frozen_gains.csv':csv(list(aggregate(pairs,keys))),
            'library.csv':csv(lib),'library_summary.csv':csv(list(aggregate(lib,keys))),
            'checks.json':json_bytes(dict(frozen=Counter(r['reason'] for r in fixed),
                                          library=Counter(r['result'] for r in lib)))}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    files = tables(args.folder)
    output_files(args.folder/'supplement',files,args.check)
    print(files['checks.json'].decode())
