"""Resource check: run the identical V5 code twice with three workers and no competing arms."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import os
from pathlib import Path

from .compare_search import V3, caps, read, require, sha, solve, source, spec

ARMS = ('v5_1','v5_2')


def control_plan():
    return dict(spec(),workers=3,arms=list(ARMS),methods=['v5'],control=source('search_control_run'),
                submission=['forward','reverse'])


def run(folder,resume):
    plan = control_plan()
    if resume:
        require(read(folder/'plan.json')==plan,'Plan drift')
    else:
        folder.mkdir(parents=True,exist_ok=False)
        caps.save(folder/'plan.json',plan)
    for key in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','VECLIB_MAXIMUM_THREADS','MKL_NUM_THREADS'):
        os.environ[key] = '1'
    with ProcessPoolExecutor(max_workers=plan['workers']) as pool:
        for i,arm in enumerate(ARMS):
            root = folder/arm
            for sub in ('routes','transport'):
                (root/sub).mkdir(parents=True,exist_ok=resume)
            for f in plan['first'].values():
                target = root/'transport'/Path(f['path']).name
                if not target.exists():
                    with target.open('xb') as stream:
                        stream.write((V3/f['path']).read_bytes())
                require(sha(target)==f['sha'],target)
            tasks = plan['tasks'][::-1] if i else plan['tasks']
            pending = []
            for j in tasks:
                path = root/'routes'/(j['key']+'.json')
                if path.exists():
                    r = read(path)
                    require(resume and r['arm']==arm and r['job']==j and 'result' in r,path)
                    continue
                pending.append(pool.submit(solve,folder,arm,j,plan['first'][j['case']]['sha']))
            print(arm,len(pending),'pending',flush=True)
            try:
                for n,f in enumerate(as_completed(pending),1):
                    f.result()
                    if n%70==0 or n==len(pending):
                        print(arm,n,flush=True)
            except Exception:
                for f in pending:
                    f.cancel()
                raise


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('folder',type=Path)
    cli.add_argument('--resume',action='store_true')
    args = cli.parse_args()
    run(args.folder,args.resume)
