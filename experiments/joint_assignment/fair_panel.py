"""Fresh transport assignments and common resource admission for the V9 comparison."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import perf_counter, sleep

from . import run_repair
from .gap_panel import caps, check_first, problem, read, require, sha, source, threads
from .run_repair import ARMS, V8, admit, slowed

V9 = V8.parent/'m6_joint_repair_20261217'
REFERENCE = '2e12b098f718bfd3e508c03f89c2f271da0f1da12e637bdcfe0252beeab16c01'


def key(j):
    return j['scenario']+'_'+j['case']


def plan():
    historical = V9/'evidence/files.json'
    require(sha(historical)==REFERENCE and sha(V9/'plan.json')==read(historical)['plan.json'],V9)
    cfg = run_repair.plan()
    require(cfg==read(V9/'plan.json'),'V9 release drift')
    jobs = read(V8/'plan.json')['tasks']
    joint = [j for j in jobs if j['policy']=='joint']
    locked = [j for j in jobs if j['policy']=='sequential']
    require(joint==cfg['tasks'] and len(joint)==len(locked)==280 and
            all(dict(j,policy='sequential',key=j['key'].removesuffix('joint')+'sequential')==s
                for j,s in zip(joint,locked)),'Unpaired policies')
    first = [s for s in locked if s['cap']==s['boxes']]
    require(len(first)==len({key(j) for j in first})==70 and
            all([j['labels'][0] for j in locked if key(j)==key(s)]==[100,80,60,50] for s in first),
            'Expected four caps per paid decision')
    return dict(reference=REFERENCE,launcher=source('fair_panel'),workers=cfg['workers'],seed=cfg['seed'],
                seconds=cfg['seconds'],iterations=cfg['iterations'],arms=list(ARMS),
                freight_seconds=cfg['seconds']/2,freight_iterations=cfg['iterations']//2,
                tasks=jobs,first=first,focus=cfg['focus'],prior=cfg['prior'],six=cfg['six'],affected=cfg['affected'])


def transport(root,arm,j):
    folder = root/arm
    path = caps.first_path(folder,j)
    require(not path.exists() and j['policy']=='sequential' and j['cap']==j['boxes'],path)
    paid = caps.transport(problem(j),j,folder)
    code = sha(path)
    check_first(path,j,code)
    require(paid['result']['info']['partial_collection'],path)
    return dict(key=j['key'],wall=paid['wall'],cpu=paid['cpu'],cutoff=False,sha256=code)


def wave_order(cfg,stage,arm):
    if stage=='freight':
        jobs = cfg['first']
    else:
        # Group jobs of similar duration in threes. Alternate which method goes
        # first, then reverse the entire sequence in the second replication.
        jobs = []
        for i in range(0,len(cfg['tasks']),6):
            block = cfg['tasks'][i:i+6]
            for side in ((0,1) if i%12==0 else (1,0)):
                jobs.extend(block[side::2])
    return jobs if arm=='forward' else jobs[::-1]


def waves(root,stage,cfg,worker,resume):
    logs = root/stage
    logs.mkdir(exist_ok=resume)
    paths = sorted(logs.glob('*.json'))
    require(not resume or (paths and read(paths[-1])['slots']==0),'Only deferred batches can resume')
    done = {a:[] for a in ARMS}
    for path in paths:
        log = read(path)
        done[log['arm']].extend(r['key'] for r in log['results'])
    index = len(paths)
    slow = resume
    threads()
    with ProcessPoolExecutor(max_workers=cfg['workers']) as pool:
        for arm in ARMS:
            jobs = wave_order(cfg,stage,arm)
            require([j['key'] for j in jobs[:len(done[arm])]]==done[arm],arm)
            todo = jobs[len(done[arm]):]
            while todo:
                start = perf_counter()
                if index:
                    sleep(1.5 if slow else .3)
                gate = admit(slow)
                tick = perf_counter()
                batch = todo[:gate['slots']]
                pending = [pool.submit(worker,root,arm,j) for j in batch]
                results = [f.result() for f in pending]
                log = dict(gate,arm=arm,results=results,next_key=todo[0]['key'],idle=tick-start,
                           elapsed=perf_counter()-tick,resumed=resume)
                caps.save(logs/f'{index:04}.json',log)
                if not batch:
                    raise SystemExit('Load remains high. Resume this stage with --resume.')
                slow = slowed(results)
                resume = False
                del todo[:len(batch)]
                index += 1
                if index%10==0 or not todo or any(r['cutoff'] for r in results):
                    print(stage,index,arm,len(todo),'remaining',round(log['elapsed'],2),'s',
                          len(batch),'workers','cuts',sum(r['cutoff'] for r in results),flush=True)


def run(root,resume=False):
    cfg = plan()
    if not resume:
        root.mkdir(parents=True,exist_ok=False)
        caps.save(root/'plan.json',cfg)
        for arm in ARMS:
            (root/arm/'transport').mkdir(parents=True)
    require(cfg==read(root/'plan.json') and not (root/'paid.json').exists(),root)
    waves(root,'freight',cfg,transport,resume)
    paid = {a:{} for a in ARMS}
    for path in sorted((root/'freight').glob('*.json')):
        log = read(path)
        for r in log['results']:
            paid[log['arm']][r['key']] = r['sha256']
    codes = {}
    for arm in ARMS:
        codes[arm] = {key(j):paid[arm][j['key']] for j in cfg['first']}
        require(all(sha(caps.first_path(root/arm,j))==codes[arm][key(j)] for j in cfg['first']),arm)
    caps.save(root/'paid.json',codes)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args()
    run(args.root,args.resume)
