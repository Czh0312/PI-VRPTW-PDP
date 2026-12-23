"""Inspect a fixed historical loss cohort, retaining every task and both repetitions."""
from collections import Counter
from math import inf

from models.common.no_batch.audit import audit_reported_solution
from models.routing.model_6.alns.warm_start import from_result
from tools.data.build_jakarta_v2 import rows
from .audit_reuse import csv, trace
from .common import EPS
from .compare_search import ARCHIVE, ARMS, METHODS, instance, original, read, require, sha
from .report_reuse import COUNTERS, compare, deltas, grouped, partitions, timing, totals
from .report_stability import repeat_pairs, stability
from .wash_schedule import retime


def historical():
    """Identify by key, not row order or the results of the new algorithm."""
    plan = original()
    hashes = read(ARCHIVE/'evidence/files.json')
    for name in ('audit/runs.csv','results/pairs.csv'):
        require(sha(ARCHIVE/name)==hashes[name],name)
    cases = rows(ARCHIVE/'results/pairs.csv')
    keys = set()
    for tag,group in partitions(cases,('joint_key',)):
        require(len(group)==2 and {x['arm'] for x in group}==set(plan['arms']),tag)
        if all(x['result']=='loss' for x in group):
            keys.add(tag['joint_key'])
    require(len(cases)==280 and len(keys)==23,'V4b reference cohort')
    return keys


def diagnosis():
    """Re-audit both old routes as free, and try retiming only on their own topologies."""
    jobs = {j['key']:j for j in original()['tasks']}
    hashes = read(ARCHIVE/'evidence/files.json')
    records = {(r['arm'],r['key']):r for r in rows(ARCHIVE/'audit/runs.csv')}
    cohort = historical()
    for pair in rows(ARCHIVE/'results/pairs.csv'):
        k,arm = pair['joint_key'],pair['arm']
        if k not in cohort:
            continue
        j = jobs[k]
        p = instance(j).with_options(free_assignment=True,pool_max=j['cap'])
        data = dict(case=j['case'],cap=j['cap'],pct=j['labels'][0],joint_key=k,arm=arm)
        batch = []
        for policy in ('sequential','joint'):
            key = pair[policy+'_key']
            row = records[arm,key]
            route = arm+'/routes/'+key+'.json'
            require(sha(ARCHIVE/route)==hashes[route],route)
            rec = read(ARCHIVE/route)
            r = rec['result']
            a = audit_reported_solution(p,r)
            require(a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles']==2 and
                    abs(a['objective']-float(row['objective']))<=EPS and len(trace(p,r,key))==50,route)
            fixed = p.assigned(r['assignment'])
            witness = retime(fixed,from_result(fixed,r),100000,inf,Counter(),r['container_pool_size']-1)
            data[policy+'_lower_pool_found'] = int(witness is not None)
            data[policy+'_retimed_pool'] = witness['pool'] if witness else None
            data[policy+'_source'] = row['seed_source']
            for stage in ('initial_cost','before','pre_truck','objective'):
                data[policy+'_'+stage] = float(row[stage])
            for move in ('vans','rebuild','assignment','exchange','retime','shift','merge','tail'):
                data[policy+'_'+move] = int(row[move+'_accepted'] or 0)
            batch.append(row)
        a,b = batch
        costs = deltas(a,b)
        require(costs['result']=='loss' and abs(costs['gain']-float(pair['gain']))<EPS,k)
        data.update(changed_orders=costs['changed_orders'],extra_e1=-costs['e1_km_gain']*j['e1_rate'],
                    extra_e2=-costs['e2_km_gain']*j['e2_rate'],extra_pack=-costs['packaging_gain'],
                    extra_pool=-costs['pool_gain'],extra_trips=-costs['e1_trips_gain'])
        for stage in ('initial_cost','before','pre_truck','objective'):
            data['gap_'+stage] = float(b[stage])-float(a[stage])
        require(abs(data['gap_objective']-sum(data['extra_'+n] for n in ('e1','e2','pack')))<EPS,k)
        yield data


def changes(runs):
    for tags,group in partitions(runs,('repeat','key','case','hub','orders','policy','pct','cap')):
        by = {r['method']:r for r in group}
        require(len(group)==len(by)==2,tags)
        a,b = [by[m] for m in METHODS]
        require(a['charge']==b['charge'] and a['first_iterations']==b['first_iterations'],tags)
        effect = deltas(a,b)
        if tags['policy']=='sequential' and effect['gain'] is not None:
            require(effect['changed_orders']==0,tags)
        yield dict(**tags,**effect)


def outcomes(pairs,focus,methods=METHODS):
    for tags,block in partitions(pairs,('joint_key','case','pct','hub')):
        by = {r['arm']:r for r in block}
        require(len(block)==len(methods)*2 and set(by)=={f'{m}_{i}' for m in methods for i in (1,2)},tags)
        for method in methods:
            a,z = (by[f'{method}_{i}'] for i in (1,2))
            yield dict(**tags,method=method,focus=int(tags['joint_key'] in focus),
                       first=a['result'],second=z['result'],gain1=a['gain'],gain2=z['gain'],
                       same_outcome=int(a['result']==z['result']),persistent_loss=int(a['result']==z['result']=='loss'))


def revisit(diag,pairs,arms=ARMS):
    by = {(r['arm'],r['joint_key']):r for r in pairs}
    for tags,block in partitions(diag,('case','pct','cap','joint_key')):
        require(len(block)==2,tags)
        row = dict(**tags)
        for d in block:
            n = d['arm'].split('_')[-1]
            row['archive_gain_'+n] = -d['gap_objective']
            row['archive_changes_'+n] = d['changed_orders']
        for attr in ('extra_e1','extra_e2','extra_pack','gap_initial_cost','gap_before','gap_pre_truck','gap_objective'):
            row['archive_mean_'+attr] = sum(t[attr] for t in block)/2
        for arm in arms:
            r = by[arm,tags['joint_key']]
            for name in ('result','gain','left_cost','right_cost','changed_orders'):
                row[arm+'_'+name] = r[name]
        yield row


def differences(stages):
    for tags,pair in partitions(stages,('key','stage','policy')):
        a,b = sorted(pair,key=lambda r:r['arm'])
        require(len(pair)==2 and (a['arm'],b['arm'])==('v5_1','v5_2'),tags)
        yield dict(**tags,same_plan=int(bool(a['solution']) and a['solution']==b['solution']),
                   same_trials=int(a['tried']==b['tried']),same_accepted=int(a['accepted']==b['accepted']),
                   reason1=a['reason'],reason2=b['reason'],cost1=a['objective'],cost2=b['objective'])


def punctual(runs,arms):
    """Secondary sensitivity only: include a cap iff all policies, methods and repetitions met time."""
    eligible = set()
    for tags,group in partitions(runs,('case','pct')):
        require(len(group)==2*len(arms) and
                {(r['arm'],r['policy']) for r in group}=={(a,p) for a in arms for p in ('joint','sequential')},
                tags)
        if all(int(r['on_time']) for r in group):
            eligible.add((tags['case'],tags['pct']))
    return [r for r in runs if (r['case'],r['pct']) in eligible]


def report(folder):
    runs = rows(folder/'audit/runs.csv')
    for row in runs:
        for field in COUNTERS:
            if field.endswith('accepted'):
                row[field] = int(row[field] or 0)
        row['pre_truck'] = row['pre_truck'] or None
    pairs = list(compare(runs))
    repeats = list(repeat_pairs(runs))
    plan = read(folder/'plan.json')
    methods,arms = plan['methods'],plan['arms']
    diag = list(diagnosis())
    focus = {r['joint_key'] for r in diag}
    review = list(revisit(diag,pairs,arms))
    require(len(pairs)==len(repeats)==280*len(methods) and len(diag)==46 and len(review)==23,'Incomplete')
    statistics = grouped(pairs+[dict(r,arm=r['arm'].split('_')[0]) for r in pairs],('arm','scenario'))
    tables = dict(pairs=pairs,repeats=repeats,summary=statistics,stability=list(stability(repeats)),
                  outcomes=list(outcomes(pairs,focus,methods)),
                  timing=list(timing(runs)),totals=list(totals(runs,rows(folder/'audit/trucks.csv'))),
                  diagnosis=diag,focus=review,stage_repeats=list(differences(rows(folder/'audit/stages.csv'))))
    on_time = punctual(runs,arms)
    if on_time:
        subset = list(compare(on_time))
        tables['on_time_pairs'] = subset
        tables['on_time_summary'] = grouped([dict(r,arm=r['arm'].split('_')[0]) for r in subset],('arm',))
        tables['on_time_stability'] = list(stability(list(repeat_pairs(on_time))))
    if len(methods)==2:
        upgrades = list(changes(runs))
        require(len(upgrades)==560,'Unmatched tasks')
        tables.update(upgrades=upgrades,changes=grouped(upgrades,('policy',)))
    return {name+'.csv':csv(records) for name,records in tables.items()}
