"""Fresh matched runs on uncompromised two-echelon networks. Seed 42, one six-second budget."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import os
from pathlib import Path
import platform
from time import perf_counter

from models.routing.model_3.alns import solve_alns as fixed_boxes
from models.routing.model_4.alns import solve_alns as free_boxes
from models.routing.model_5.alns import solve_alns as calendar
from tools.data.build_jakarta_v2 import digest, rows
from . import phase5, phase8_caps as caps
from .common import K1, K2
from .phase8_pilot import PAPER, SECONDS, source_hashes
from .phase8_sensitivity import RATIOS, TIGHT, WASHES, configure
from .strict_inputs import (DATA, PHYSICAL, SEED, PROJECT_ROOT, PROFILE, load, require,
                            sha, strict_network)

PUBLISHED = '13790fab06328d045068cb1103f74fae09a046d525753fb78c218ce6bc8578a0'
CONTROLS = dict(PAPER, M3=fixed_boxes, M4=free_boxes, M5=calendar)
LEVELS = (*PHYSICAL, *WASHES, *RATIOS)


def read(path):
    return json.loads(path.read_bytes())


def caps_for(level):
    require(level in LEVELS, level)
    return caps.RATIOS if level in PHYSICAL else TIGHT


def configured(file, level, model):
    p = load(DATA/file,model)
    if level in RATIOS or level in WASHES:
        p = configure(p,level)
    return p


def instance(job):
    path = DATA/job['file']
    require(sha(path)==job['sha256'],path)
    p = configured(job['file'],job['scenario'],job['model'])
    require(len(p.orders)==job['orders'] and p.total==job['boxes'] and p.cost_profile.hash==job['profile']
            and p.cost_profile.rates['e1_distance_cost_per_km']==job['e1_rate']
            and p.cost_profile.rates['e2_distance_cost_per_km']==K2 and
            p.operating_policy.cleaning_duration==job['wash_min']*60,job['key'])
    strict_network(p,job['radius'])
    return p


def solve_sources():
    result = source_hashes()
    for folder in ['model_3','model_4','model_5']:
        for path in (PROJECT_ROOT/'models/routing'/folder).rglob('*.py'):
            result[path.relative_to(PROJECT_ROOT).as_posix()] = digest(path.read_text(encoding='utf8').encode())
    for name in ['strict_inputs','strict_experiment','phase8_caps','phase8_sensitivity','phase8_inputs','phase4','common']:
        path = Path(__file__).with_name(name+'.py')
        result[path.relative_to(PROJECT_ROOT).as_posix()] = digest(path.read_text(encoding='utf8').encode())
    return result


def plan(folder,workers):
    require(workers>0 and sha(DATA/'checksums.json')==PUBLISHED,'Unknown strict release')
    for name,code in read(DATA/'checksums.json').items():
        require(sha(DATA/name)==code,name)
    checks=read(folder/'inputs/checks.json')
    require(checks['input_sha256']==PUBLISHED and checks['six_model_checks']==630 and
            checks['network_checks']==735 and checks['min_seconds']>0,'Input audit incomplete')
    catalog=rows(DATA/'case_index.csv')
    require(len(catalog)==735 and all(r['split']=='development' and 1<=int(r['case'][-2:])<=7
                                     for r in catalog),'Development only')
    result = []
    for level in LEVELS:
        physical = level if level in PHYSICAL else 'strict'
        panel = [r for r in catalog if r['scenario']==physical and
                 (level=='strict' or r['case'].endswith('_R01'))]
        require(len(panel)==(105 if level=='strict' else 15),level)
        p = configured(panel[0]['file'], level, 6)
        for rec in panel:
            case,boxes = rec['case'],int(rec['boxes'])
            common = dict(case=case,scenario=level,file=rec['file'],sha256=rec['sha256'],seed=SEED,
                          seconds=SECONDS,orders=int(rec['orders']),boxes=boxes,profile=p.cost_profile.hash,
                          e1_rate=p.distance_cost['e1'],e2_rate=K2,wash_min=WASHES.get(level,15),
                          radius=float(rec['min_original_offsite_km']))
            for cap,labels in caps.caps(boxes).items():
                marks=[n for n in labels if n in caps_for(level)]
                if marks:
                    for method in phase5.POLICIES:
                        result.append(dict(**common,key=f'{level}_{case}_{cap}_{method}',model=6,
                                           cap=cap,labels=marks,policy=method))
            methods = CONTROLS if level=='strict' else PAPER if level=='mixed' or level in RATIOS else ()
            for method in methods:
                result.append(dict(**common,key=f'{level}_{case}_{method}',policy=method,model=int(method[1])))
    counts = Counter(j['policy'] for j in result)
    require(counts==dict(fixed=960,sequential=960,joint=960,M1=165,M2=165,M3=105,M4=105,M5=105)
            and len(result)==len(set(r['key'] for r in result))==3525,counts)
    n_first = len({(r['case'],r['scenario']) for r in result})
    return dict(input_sha256=PUBLISHED,source=solve_sources(),seed=SEED,seconds=SECONDS,
                iterations=phase5.ITERATIONS,workers=workers,threads=1,platform=platform.system(),
                python=platform.python_version(),counts=counts,first_stages=n_first,
                serial_s=SECONDS*len(result),net_s=SECONDS*(len(result)-(counts['sequential']-n_first)/2),
                tasks=result)


def solve(job,folder):
    p = instance(job)
    method = job['policy']
    if job['model']!=6:
        start=perf_counter()
        r=CONTROLS[method](p,max_time=SECONDS,max_iterations=phase5.ITERATIONS,seed=SEED)
        record=dict(result=r,wall=perf_counter()-start)
        r.pop('audit',None)
        require(r['info'].get('objective') is None or r.get('objective_mode')=='cost',job['key'])
        return record
    p = p.with_options(pool_max=job['cap'],free_assignment=True)
    require(p.objective_mode=='total_cost' and not p.restricted_trip_domain,job['key'])
    first = caps.transport(p,dict(job,cap=p.total),folder) if method=='sequential' else None
    if first and not first['result']['feasible']:
        record=dict(result=None,reason='no_transport_assignment',wall=first['wall'])
    else:
        record=phase5.schedule(p,method,SEED,SECONDS,first)
        info=record['result']['info']
        require(info['objective_mode']=='total_cost' and info['pool_max']==job['cap'],job['key'])
    if first:
        record['first_sha256']=sha(caps.first_path(folder,job))
    return record


def worker(folder,job):
    try:
        record=solve(job,folder)
        status=record['result']['info'].get('status','UNKNOWN') if record['result'] else 'NO_SOLUTION_FOUND'
    except Exception as exc:
        status,record='ERROR',dict(error=f'{type(exc).__name__}: {exc}')
    caps.save(folder/'routes'/(job['key']+'.json'),dict(job=job,**record))
    return status

def run(folder,workers,stage,resume):
    spec=plan(folder,workers)
    if resume:
        require(read(folder/'plan.json')==spec,'Inputs, solver or resources have changed')
    else:
        for sub in ('routes','transport'):
            (folder/sub).mkdir(exist_ok=False)
        caps.save(folder/'plan.json',spec)
    print(len(spec['tasks']),'tasks',spec['counts'],spec['net_s'],'net seconds',workers,'workers',flush=True)
    if stage=='plan':
        return
    for env in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS'):
        os.environ[env]='1'
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for section in ('base','paired'):
            if stage in ('base','paired') and section!=stage:
                continue
            for n in (7,20,50):
                # One paid first-stage writer per case and scenario. Finish the loosest cap first.
                for pct in (*caps.RATIOS,0):
                    todo=[]
                    for j in spec['tasks']:
                        if ((j['scenario']=='strict')!=(section=='base') or j['orders']!=n or
                            j.get('labels',[0])[0]!=pct or
                            stage=='smoke' and (j['case']!='CS1_007_R01' or section!='base')):
                            continue
                        path=folder/'routes'/(j['key']+'.json')
                        if path.exists():
                            saved=read(path)
                            require(saved['job']==j and 'error' not in saved, path)
                            if j['policy']=='sequential':
                                require(saved['first_sha256']==sha(caps.first_path(folder,j)),path)
                        else:
                            todo.append(j)
                    if not todo:
                        continue
                    futures=[pool.submit(worker,folder,j) for j in todo]
                    counts=Counter()
                    for i,f in enumerate(as_completed(futures),1):
                        counts[f.result()]+=1
                        if i%60==0 or i==len(todo):
                            print(section,n,pct or 'controls',i,'/',len(todo),dict(counts),flush=True)
                    require(not counts['ERROR'],'Inspect recorded error, original file retained')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--workers',type=int,default=8)
    parser.add_argument('--stage',choices=('plan','smoke','base','paired','all'),default='all')
    parser.add_argument('--resume',action='store_true')
    args=parser.parse_args()
    run(args.folder,args.workers,args.stage,args.resume)
