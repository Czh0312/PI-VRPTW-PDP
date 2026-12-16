"""Verify audit coverage and raw byte integrity. Never solve or update a frozen record."""
import argparse
from collections import Counter
from pathlib import Path

from tools.data.build_jakarta_v2 import digest, json_bytes, rows
from .strict_experiment import DATA, SEED, plan, read, require, sha
from .verify_strict import BLOCKS, output_files


def check_block(path, expected, plans, first, sources):
    """An independent count by order ID, including all paper and first-stage rows."""
    by_key = {x['key']:x for x in plans}
    require(len(by_key)==len(plans) and set(by_key)==set(expected),path)
    counts, units, seen = Counter(),Counter(),set()
    for r in rows(path/'chains.csv'):
        key = r['key']
        job = expected.get(key) or first[key]
        paper = job['model'] in (1,2)
        require((key,r['order']) not in seen and r['site'] and r['truck_out'] and r['van_out'],key)
        seen.add((key,r['order']))
        fields = ['issued','site_ready','delivered']
        back = ['collection','site_return','truck_pickup','depot_return','clean_ready']
        if paper:
            require(not any(r[k] for k in back+['van_back','truck_back']),key)
        else:
            require(r['van_back'] and r['truck_back'],key)
            fields += back
        times = [int(r[k]) for k in fields]
        require(times==sorted(times) and 25200<=times[0] and times[-1]<=111600,key)
        units[key] += int(r['units'])
        counts[key] += 1
    for k,j in (expected|first).items():
        ok = int(by_key[k]['final_replay']) if k in expected else j['valid']
        require(ok in (0,1) and units[k]==ok*j['boxes'] and counts[k]==ok*j['orders'],k)
    require(len(sources)==len(plans)+len(first),path)
    return len(seen)


def release(folder):
    spec = read(folder/'plan.json')
    require(spec==plan(folder,spec['workers']) and spec['seed']==42,'Changed frozen plan')
    jobs = {j['key']:j for j in spec['tasks']}
    proofs = read(folder/'audit/index/hashes.json')
    require(set(proofs['blocks'])==set(BLOCKS) and proofs['plan_sha256']==sha(folder/'plan.json'),'Audit')
    raw, total, records, stages = {},0,0,0
    for b in BLOCKS:
        src = folder/'audit'/b
        for name,code in proofs['blocks'][b].items():
            require(sha(src/name)==code,src/name)
        plans = rows(src/'runs.csv') + rows(src/'controls.csv')
        marked = {r['key']:jobs[r['key']] for r in plans}
        sample = {(j['scenario'],j['case']):j for j in marked.values() if j['model']==6}
        first = {r['key']:dict(sample[r['scenario'],r['case']],valid=int(r['status']=='FEASIBLE'))
                 for r in rows(src/'transport.csv')}
        require(all(j['seed']==SEED and 1<=int(j['case'][-2:])<=7 for j in marked.values()),b)
        codes = read(src/'sources.json')
        require(not set(codes).intersection(raw),b)
        total += check_block(src,marked,plans,first,codes)
        records += len(marked)
        stages += len(first)
        raw.update(codes)
    stock = folder/'stock'
    extra = read(stock/'plan.json')
    require(extra['parent_sha256']==sha(folder/'plan.json'),'Stock parent')
    probes = {j['key']:j for j in extra['tasks']}
    require(len(probes)==560 and all(j['case'] in {s['case'] for s in jobs.values()}
            and j['seed']==42 and j['seconds']==6 and j['scenario']=='strict' for j in probes.values()), 'Probe jobs')
    src = stock/'audit'
    codes = read(src/'sources.json')
    additional = check_block(src,probes,rows(src/'runs.csv'),{},codes)
    raw.update({'stock/routes/'+k+'.json':v for k,v in codes.items()})
    require(records==3525 and stages==285 and len(raw)==4370,'Incomplete sources')
    require(set(raw)=={p.relative_to(folder).as_posix() for d in ('routes','transport','stock/routes')
                       for p in (folder/d).glob('*.json')},'Missing or unindexed plans')
    for name in ('results','prices','library','bounds','inputs','figures','intervals'):
        require((folder/name).is_dir(),name)
    for name in ('comparison','sensitivity','facilities'):
        require((folder/'figures'/(name+'.png')).is_file(),name)
    require(read(folder/'results/checks.json')['order_routes']==total,'Unmatched accepted orders')
    files = {p.relative_to(folder).as_posix():sha(p) for p in sorted(folder.rglob('*'))
             if p.is_file() and 'evidence' not in p.relative_to(folder).parts and
             p.suffix in ('.png','.csv','.json')}
    require(all(files[k]==v for k,v in raw.items()),'Raw evidence changed')
    modules = sorted([*Path(__file__).parent.glob('strict_*.py'),Path(__file__).with_name('verify_strict.py'),
                      Path(__file__).with_name('plot_strict.py')])
    sources = {p.name:digest(p.read_text(encoding='utf8').encode()) for p in modules}
    info = dict(seed=SEED,tasks=records,first=stages,probes=len(probes),artifacts=len(files),
                accepted_orders=total,probe_orders=additional,
                inputs=sha(DATA/'checksums.json'),manifest=sha(folder/'plan.json'))
    return {'checks.json':json_bytes(info),'files.json':json_bytes(files),'modules.json':json_bytes(sources)}


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    results = release(args.folder)
    output_files(args.folder/'evidence',results,args.check)
    print(results['checks.json'].decode())
