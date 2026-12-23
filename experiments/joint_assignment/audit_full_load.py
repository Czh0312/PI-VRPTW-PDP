"""Independent replay, with a fresh V6 prefix and the sealed same-rule control."""
import argparse
from collections import Counter
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes, rows
from .audit_gap import csv, groups, ledger, outcome, output_files, trace, v6rows
from .common import EPS
from .diagnose_gap import excess, physical
from .gap_panel import problem, read, require, route, sha, source
from .run_full_load import ARMS, REFERENCE, plan
from .stable_seed import identity
from .verify_phase8_caps import check_solution


def inspect(rec,p,j,cfg,arm,reference):
    k = j['key']
    base = rec['prefix']
    _,prior = v6rows(dict(base,job=j),j,p,cfg,'v6')
    q = p.with_options(free_assignment=True,pool_max=j['cap'])
    r = rec['result']
    info = r['info']
    require(rec['job']==j and rec['arm']==arm and rec['wall']>=prior['wall'] and
            info['free_assignment'] and info['partial_collection'] and info['seed']==j['seed']
            and rec['final_id']==identity(r,q) and
            prior['iterations']+rec['counts']['evaluated']==info['iterations']<=cfg['iterations'],k)
    a = check_solution(q,r,k)
    require(a and len(trace(q,r,k))==50 and ledger(arm,j,r) and
            abs(r['cost_components']['cleaning']-.1*j['boxes'])<EPS,k)
    prev = prior['objective']
    for change in rec['history']:
        require(change['objective']<prev-EPS and prior['wall']<=change['seconds']<=rec['wall'],k)
        prev = change['objective']
    require(prev==a['objective'] and (rec['history'] or prior['final_id']==rec['final_id']),k)
    value = dict(objective=a['objective'],e1_km=a['distances']['e1'],e2_km=a['distances']['e2'],
                 transport=a['transport_cost'],packaging=a['objective']-a['transport_cost'],
                 pool=r['container_pool_size'],assignment='|'.join(r['assignment'][o.customer] for o in p.orders),
                 **physical(q,r))
    delta = excess(j,reference,value)
    diff = excess(j,prior,value)
    return dict(key=k,case=j['case'],scenario=j['scenario'],arm=arm,wall=rec['wall'],late=int(rec['wall']>j['seconds']),
                iterations=info['iterations'],cutoff=int(rec['cutoff']),prefix=prior['objective'],
                control=reference['objective'],candidate=a['objective'],saving=-diff['objective_delta'],
                prefix_result=outcome(prior['objective']-reference['objective']),
                result=outcome(delta['objective_delta']),control_trips=reference['trucks'],prefix_trips=prior['trucks'],
                new_trips=value['trucks'],prefix_id=prior['final_id'],final_id=rec['final_id'],
                steps='|'.join(v['stage'] for v in rec['history']),
                saved_e1=-diff['e1'],saved_e2=-diff['e2'],saved_pool=-diff['pool_cost'],**delta)


def summarize(records):
    out = []
    for arm in ARMS:
        for scope in ('all','focus','residual','strict','mixed'):
            block = [r for r in records if r['arm']==arm and
                     (scope in ('all',r['scenario']) or r.get(scope)==1)]
            results = Counter(r['result'] for r in block)
            fields = ('saving','objective_delta','control','candidate','saved_e1','saved_e2','saved_pool',
                      'e1','e2','pool_cost','late','cutoff','same_final','both_loss')
            totals = {k:sum(r[k] for r in block) for k in fields}
            out.append(dict(arm=arm,scope=scope,n=len(block),win=results['win'],tie=results['tie'],
                         loss=results['loss'],max_wall=max(r['wall'] for r in block),
                         mean_wall=sum(r['wall'] for r in block)/len(block),
                         max_iterations=max(r['iterations'] for r in block),
                         improved=sum(r['saving']>EPS for r in block),
                         prefix_loss=sum(r['prefix_result']=='loss' for r in block),
                         single_load=sum(r['new_trips']==1 for r in block),
                         gap_pct=100*totals['objective_delta']/totals['control'],**totals))
    return out


def combine(results,labels):
    """Scenario analysis, not a third run. Decide by cap alone, never by cost.

    Use the same submission direction for every job within each table.
    """
    alt = {(r['arm'],r['key']):r for r in results}
    merged = {}
    comparisons = []
    for original in rows(REFERENCE/'audit/comparisons.csv'):
        if original['comparison'] not in ('v6','repeat'):
            continue
        arm = 'reverse' if original['comparison']=='v6' else 'forward'
        k = original['key']
        full = original['pct']=='100'
        require(full==((arm,k) in alt),k)
        r = alt[arm,k] if full else original
        label = labels[k]
        item = merged.setdefault(k,{n:label[n] for n in
                                    ('key','case','scenario','pct','cap','focus','seq','v5_gap','old_gap',
                                     'old_gate','matched_gate')})
        gap = float(r['objective_delta'])
        require(abs(float(r['control'])-float(label['seq']))<EPS and outcome(gap)==r['result'],k)
        item.update(method='full_load' if full else 'v6',same_final=int(r['same_final'] if full else label['same_final']))
        item[arm+'_gap'] = gap
        item[arm+'_result'] = r['result']
        for n in ('e1','e2','pool_cost','largest_extra','changed_orders','trucks_delta'):
            item[arm+'_'+n] = r[n]
        fields = ('control','objective_delta','e1','e2','pool_cost','radial_cost','van_route_cost',
                  'pool_delta','paired_delta','d_stops_delta','p_stops_delta','changed_orders')
        comparisons.append(dict(comparison=arm,scenario=label['scenario'],pct=int(label['pct']),
                                focus=int(label['focus']),joint=float(label['seq'])+gap,
                                result=r['result'],**{n:float(r[n]) for n in fields}))
    require(len(merged)==280 and len(comparisons)==560,'Incomplete cap merge')
    for item in merged.values():
        item['both_loss'] = int(all(item[arm+'_result']=='loss' for arm in ARMS))
    priority = sorted((r for r in merged.values() if r['both_loss']),
                      key=lambda r:-(r['forward_gap']+r['reverse_gap']))
    return {'combined.csv':csv(list(merged.values())),'combined_groups.csv':csv(list(groups(comparisons))),
            'residual.csv':csv(priority)}


def verify(root,check):
    cfg = plan()
    require(read(root/'plan.json')==cfg,'Source changed')
    codes = read(REFERENCE/'evidence/files.json')
    for f in ('plan.json','audit/runs.csv','audit/details.csv','audit/comparisons.csv'):
        require(sha(REFERENCE/f)==codes[f],f)
    panel = read(REFERENCE/'plan.json')
    controls = {r['key']:r for r in rows(REFERENCE/'audit/runs.csv') if r['arm']=='sequential'}
    labels = {r['key']:r for r in rows(REFERENCE/'audit/details.csv')}
    results = []
    for arm in ARMS:
        require({f.stem for f in (root/arm/'routes').glob('*.json')}=={j['key'] for j in cfg['tasks']},arm)
    for j in cfg['tasks']:
        key = j['key']
        p = problem(j)
        seq = controls[key.removesuffix('joint')+'sequential']
        reference = dict(assignment=seq['assignment'])
        for n in ('objective','transport','packaging','e1_km','e2_km','radial'):
            reference[n] = float(seq[n])
        for n in ('trucks','vans','d_stops','p_stops','used_sites','paired','single_vans','pool'):
            reference[n] = int(seq[n])
        pair = [inspect(read(route(root,arm,j)),p,j,panel,arm,reference) for arm in ARMS]
        for r in pair:
            focus = int(labels[key]['focus'])
            r.update(focus=focus,residual=focus*int(labels[key]['both_loss']),
                     same_final=int(pair[0]['final_id']==pair[1]['final_id']),
                     both_loss=int(all(t['result']=='loss' for t in pair)))
        results.extend(pair)
    require(len(results)==140 and sum(r['focus'] for r in results)==126 and
            sum(r['residual'] for r in results)==66,'Full-stock cohort drift')
    output_files(root/'audit',{'pairs.csv':csv(results),'summary.csv':csv(summarize(results)),
                               **combine(results,labels)},check)
    files = {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
             if p.suffix in ('.csv','.json') and 'evidence' not in p.relative_to(root).parts}
    output_files(root/'evidence',{'files.json':json_bytes(files),'modules.json':json_bytes(
        {key:source(key) for key in ('audit_full_load','audit_gap','diagnose_gap')})},check)
    print(len(results),'full-stock solutions verified')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    verify(args.folder,args.check)
