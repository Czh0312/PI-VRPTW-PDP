"""Archive-only diagnosis: re-sequence the same two-order tours, no new orders or mappings."""
import argparse
from collections import Counter
from math import inf
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes, rows
from .audit_dispatch import patterns, trace
from .common import EPS
from .compare_dispatch import BASE, caps, instance, plan, read, reference, require, sha
from .dispatch_v2 import _offer, evaluate, from_result, van_moves
from .verify_strict import csv, output_files


def same_tours(q,r):
    """Only change the action sequence within one van tour. Keep vehicles, truck stops and order sets."""
    current = from_result(q,r)
    current.initial_loads.clear()
    original = r['info']['objective']
    best,winner = original,None
    tries = accepted = 0
    pending = [van_moves(q,current,inf)]
    while pending:
        batch = pending.pop()
        if not batch:
            continue
        for choice in range(len(batch[0][2]) if len(batch)==1 else 1):
            trial = _offer(current,batch,choice)
            value = evaluate(q,trial)
            tries += 1
            if value and value['result']['feasible'] and value['objective']<best-EPS:
                current,winner,best = trial,value['result'],value['objective']
                accepted += 1
                break
        else:
            if len(batch)>1:
                k = len(batch)//2
                pending.extend((batch[k:],batch[:k]))
    return winner,dict(original=original,after=best,saving=original-best,trials=tries,accepted=accepted)


def diagnose(folder):
    hashes = reference()
    file = 'results/runs.csv'
    require(sha(BASE/file)==hashes[file] and read(folder/'plan.json')==plan(),'Unexpected source')
    lookup = {r['key']:r for r in rows(BASE/file)}
    history,probes,missing,proofs = [],[],[],{}
    for job in read(folder/'plan.json')['tasks']:
        k = job['key']
        r = lookup[k]
        require(r['case']==job['case'] and int(r['seed'])==42 and int(r['cap'])==job['cap'],k)
        path = 'routes/'+k+'.json'
        require(sha(BASE/path)==hashes[path],k)
        record = read(BASE/path)
        require(record['job']==job,k)
        result = record['result']
        history.append(dict(r,arm='archive',**patterns(result)))
        if not result['feasible']:
            prior = read(caps.first_path(BASE,job))['result']
            sites = Counter(prior['assignment'].values())
            info = result['info']
            missing.append(dict(key=k,orders=len(prior['assignment']),sites=len(sites),
                                counts='|'.join(f'{s}={v}' for s,v in sorted(sites.items())),
                                first_pool=prior['container_pool_size'],cap=job['cap'],first_trips=len(prior['e1_trips']),
                                locked_seed=record['locked_seed'],release_seeds=info['release_seed_count'],
                                wave_seeds=info['wave_seed_count'],iterations=info['iterations'],
                                initial_objective=info['initial_objective']))
            continue
        if job['scenario']!='tight' and not (job['case']=='CS5_050_R04' and job['scenario']=='strict'
                                            and job['labels']==[50]):
            continue
        q = instance(job).with_options(pool_max=job['cap']).assigned(result['assignment'])
        winner,details = same_tours(q,result)
        original = patterns(result)
        after = patterns(winner or result)
        probes.append(dict(key=k,case=r['case'],scenario=r['scenario'],policy=r['policy'],pct=r['pct'],
                           e2_before=r['e2_km'],e2_after=winner['audit']['distances']['e2'] if winner else r['e2_km'],
                           ddpp_before=original['ddpp'],ddpp_after=after['ddpp'],pool_before=r['pool'],
                           pool_after=winner['container_pool_size'] if winner else r['pool'],**details))
        if winner:
            a = winner.pop('audit')
            require(a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles']==2
                    and abs(a['distances']['e1']-float(r['e1_km']))<EPS,k)
            winner['assignment'] = result['assignment']
            trace(q,winner,k)
            proofs[k] = winner
    require(len(history)==1020 and len(missing)==4 and len(probes)==122,'Archive coverage')
    return {'archive.csv':csv(history),'missing.csv':csv(missing),'same_tours.csv':csv(probes),
            'witnesses.json':json_bytes(proofs)}


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    files = diagnose(args.folder)
    output_files(args.folder/'diagnosis',files,args.check)
    print('Verified archive, 122 fixed-topology diagnostics')
