"""Follow-up on every tight instance. Reserve clean returns in the initial routes."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from time import perf_counter, process_time
import os

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.alns.evaluator import evaluate, _waiting_options, _wash_links
from models.routing.model_6.alns.release import _mappings, _batches, _build
from models.routing.model_6.alns.warm_start import from_result
from . import dispatch_v2 as v2, phase5
from .compare_dispatch import (BASE, SECONDS, SEED, caps, check_first, digest, instance,
                               plan, read, require, sha)
from .common import EPS


def wait_for_clean(fixed,state,value,stop,counts,limit):
    """Bind a new issue to an actual completed wash, then decode both fleets again."""
    links = _wash_links(state)
    if not links:
        return state,value
    trials = 0
    while trials<8 and counts['evaluated']<limit and perf_counter()<stop:
        choices = _waiting_options(state,value,links,set())
        for *_,a,b in choices:
            if trials>=8 or counts['evaluated']>=limit or perf_counter()>=stop:
                return state,value
            candidate = state.copy()
            candidate.reuse.append((a,b))
            tested = evaluate(fixed,candidate)
            trials += 1
            counts['evaluated'] += 1
            if (tested and tested['result']['feasible'] and
                    tested['objective']<value['objective']-EPS):
                state,value = candidate,tested
                counts['wait_accepted'] += 1
                break
        else:
            break
    return state,value


def clean_seed(q,initial,stop,counts,limit):
    """Try a working stock near the largest dispatch wave, priced at the true cap."""
    best = initial
    fixed_map = input_assignment(q)
    cost = float('inf')
    if initial is not None:
        fixed = q.assigned(initial['assignment']) if q.free_assignment else q
        audit = v2.audit_solution(fixed,initial)
        require(audit['valid'],audit['errors'])
        cost = audit['objective']
    if q.order_count<12:
        return best
    choices = []
    for mapping in _mappings(q):
        if perf_counter()>=stop:
            break
        require(q.free_assignment or mapping==fixed_map,'Locked assignment changed')
        fixed = q.assigned(mapping) if q.free_assignment else q
        waves = _batches(fixed,True)
        if not waves:
            continue
        peak = max(sum(o.count for o in block) for block in waves)
        # A tighter internal construction target never changes the objective or admissible fleet.
        lean = fixed.with_options(pool_max=peak,free_assignment=False)
        choices.append((mapping,fixed,lean,waves))
    for mode,returns in [('distance','round'),('fast','round'),('distance','partial')]:
        for mapping,fixed,lean,waves in choices:
            if perf_counter()>=stop or counts['evaluated']>=limit:
                return best
            state = _build(lean,waves,4,mode,returns,stop)
            if state is None:
                continue
            value = evaluate(fixed,state)
            counts['evaluated'] += 1
            if not value or not value['result']['feasible']:
                continue
            if value['objective']<cost-EPS:
                best = dict(value['result'],assignment=mapping)
                counts['clean_seed_accepted'] += 1
                cost = value['objective']
    return best


def schedule(p,policy,first):
    require(p.free_assignment and p.objective_mode=='total_cost' and
            (policy=='sequential')==(first is not None),policy)
    charge = first['wall'] if first else 0.
    prior = first['result'] if first else None
    limit = phase5.ITERATIONS-(prior['info']['iterations'] if prior else 0)
    start,cpu = perf_counter(),process_time()
    seconds = SECONDS-charge
    deadline = start+seconds
    counts = Counter()
    q = p
    warm = source = None
    locked = 0
    if prior:
        q = p.assigned(prior['assignment'])
        warm,source,locked = v2.locked_seed(q,prior,start+.22*seconds,limit,counts)
    extra = min(.11*seconds,.008*p.order_count)
    initial = clean_seed(q,warm,perf_counter()+extra,counts,limit)
    if initial is not warm:
        source = 'clean_wave'
    reserve = min(.25*seconds,.015*q.order_count) if q.order_count>=12 else .025
    search = deadline-reserve-perf_counter()
    require(search>0 and limit>counts['evaluated'],'ALNS allowance')
    result = solve_alns(q,seed=SEED,max_time=search,max_iterations=limit-counts['evaluated'],
                        initial_result=initial)
    if prior:
        result['assignment'] = prior['assignment']
    pre = perf_counter()
    remaining = limit-result['info']['iterations']
    until = deadline-min(.105,.16*reserve)
    result = v2.improve(q,result,until,remaining,start,counts)
    info = result['info']
    if 'dispatch' not in info:
        info['iterations'] += counts['evaluated']
        info['evaluations'] += counts['evaluated']
    used = counts['evaluated']
    if result['feasible'] and perf_counter()<deadline-.014 and used<remaining:
        mapping = result['assignment']
        fixed = q.assigned(mapping) if q.free_assignment else q
        state = from_result(fixed,result)
        state.initial_loads.clear()
        value = evaluate(fixed,state)
        counts['evaluated'] += 1
        if value and value['result']['feasible']:
            _,candidate = wait_for_clean(fixed,state,value,deadline-.009,counts,remaining)
            if candidate['objective']<info['objective']-EPS:
                result = v2._finalize(q,result,candidate['result'],mapping,Counter(),start)
    info.update(dispatch=dict(counts),iterations=info['iterations']+counts['evaluated']-used,
                evaluations=info['evaluations']+counts['evaluated']-used)
    spent,work = perf_counter()-start,process_time()-cpu
    info['dispatch'].update(search_seconds=search,refine_wall=perf_counter()-pre,reserved=reserve,
                            after=info.get('objective'))
    require(info['iterations']<=limit and info['seed']==SEED,'Seed or budget')
    phase5.check(q,result)
    result.pop('audit',None)
    return dict(result=result,policy=policy,wall=spent+charge,cpu=work+(first['cpu'] if first else 0.),
                first_seconds=charge,solver_seconds=search,iteration_limit=limit,
                locked_seed=source,locked_evaluations=locked)


def supplement(folder):
    spec = plan()
    require(read(folder/'plan.json')==spec, 'Changed comparison')
    return dict(base=sha(folder/'plan.json'),source=digest(Path(__file__).read_text(encoding='utf8').encode()),
                seed=SEED,seconds=SECONDS,workers=spec['workers'],iterations=spec['iterations'],
                first={n:h for n,h in spec['first'].items() if n.startswith('transport/tight_')},
                tasks=[j for j in spec['tasks'] if j['scenario']=='tight'])


def solve_one(root,j,code):
    p = instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    first = check_first(caps.first_path(root,j),j,code) if j['policy']=='sequential' else None
    rec = schedule(p,j['policy'],first)
    if first:
        rec['first_sha256'] = code
    path = root/'routes'/(j['key']+'.json')
    require(not path.exists(),path)
    caps.save(path,dict(job=j,**rec))
    return rec['result']['info']['status']


def verify(folder,check):
    from .audit_dispatch import audit_block, output_files
    root = folder/'sync'
    spec = supplement(folder)
    require(spec==read(root/'plan.json') and len(spec['tasks'])==120,'Follow-up changed')
    for n in (50,20,7):
        jobs = [j for j in spec['tasks'] if j['orders']==n]
        files = audit_block(root,spec,'sync',jobs,0)
        dest = root/'audit'/('tight'+str(n))
        output_files(dest,files,check or dest.exists())
        print(files['checks.json'].decode(),flush=True)


def run(folder,resume):
    root = folder/'sync'
    spec = supplement(folder)
    if resume:
        require(read(root/'plan.json')==spec,'Unexpected follow-up')
    else:
        (root/'routes').mkdir(parents=True,exist_ok=False)
        (root/'transport').mkdir()
        caps.save(root/'plan.json',spec)
    for rel,code in spec['first'].items():
        path = root/rel
        if not path.exists():
            with path.open('xb') as f:
                f.write((BASE/rel).read_bytes())
        require(sha(path)==code,path)
    for k in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
        os.environ[k]='1'
    with ProcessPoolExecutor(max_workers=spec['workers']) as pool:
        futures = []
        for n in (50,20,7):
            for j in spec['tasks']:
                if j['orders']!=n:
                    continue
                path = root/'routes'/(j['key']+'.json')
                if path.exists():
                    require(resume and read(path)['job']==j,path)
                    continue
                code = spec['first'][caps.first_path(BASE,j).relative_to(BASE).as_posix()]
                futures.append(pool.submit(solve_one,root,j,code))
        counter = Counter()
        for i,f in enumerate(as_completed(futures),1):
            counter[f.result()]+=1
            if i%40==0:
                print(i,counter,flush=True)
    verify(folder,False)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--resume',action='store_true')
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    if args.check:
        verify(args.folder,True)
    else:
        run(args.folder,args.resume)
