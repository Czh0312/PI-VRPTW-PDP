from common_case import *
import datetime,traceback,gc
def run(k,m,seconds=30):
    dest=here/'native'/k/f'M{m}.json'
    if dest.exists():
        saved(dest,k,m)
        return
    p,cfg=inst(k,m)
    start=time.perf_counter()
    when=datetime.datetime.now().astimezone().isoformat()
    with contextlib.redirect_stdout(io.StringIO()):
        r=solve_routing(model=m,method='exact',problem=p,seed=42,exact_time=seconds,exact_backend=cfg['exact_backend'])
    elapsed=time.perf_counter()-start
    info=r['info']
    valid=info.get('objective') is not None and bool(r.get('cost')) and bool(r.get('e1_trips'))
    if valid:
        verify(p,m,r)
    meta=dict(stamped(k,m,r),seconds=seconds,seed=42,entry=when,elapsed=elapsed,valid=valid)
    dump(dest,meta)
    return [k,m,round(elapsed,2),info['status'],valid,info.get('objective'),info.get('bound',info.get('best_bound')),
        info.get('gap',info.get('mip_gap')),r.get('container_pool_size')]
if __name__=='__main__':
    for k in keys:
        for m in models:
            if sys.argv[1:] and (k+str(m)) not in sys.argv[1:]:continue
            try:
                row=run(k,m)
                if row:
                    with (here/'native-log.txt').open('a',encoding='utf-8') as f:
                        print(*row,file=f)
                    print(*row,flush=True)
            except Exception:
                with (here/'native-errors.txt').open('a',encoding='utf-8') as f:
                    print(k,m,file=f)
                    traceback.print_exc(file=f)
                traceback.print_exc()
            gc.collect()
