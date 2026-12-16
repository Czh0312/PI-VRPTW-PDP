"""Versioned, development-only two-echelon inputs. Original co-located files are read-only."""
import argparse
from collections import Counter
from copy import deepcopy
from math import dist, isclose
import json
from pathlib import Path

from tools.configuration.loader import PROJECT_ROOT
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import ROOT, rows, digest, json_bytes
from .phase8_inputs import development_paths, RELEASE_SHA256, sha
from .phase8_pilot import RELEASE
from .phase8_scenarios import (PAIRS, PROFILE, SEED, load, location, relocate, require,
                               settings, transform, check_case)

VERSION = 'jakarta_strict_v1'
DATA = PROJECT_ROOT/'data'/VERSION
PHYSICAL = ('strict', 'waves', 'use', 'medium', 'tight', 'mixed', 'stress')
SIZES = ('small','medium','large')


def subdir(level):
    return Path('scenarios')/level if level!='strict' else Path('.')


def rebuild():
    """The five locations depend only on the previously published facilities."""
    require(sha(PAIRS/'checksums.json') == RELEASE, 'Unexpected paired data version')
    locked = json.loads((PAIRS/'checksums.json').read_bytes())
    require(sha(PAIRS/'design.json')==locked['design.json'], 'Relocation rules changed')
    design = json.loads((PAIRS/'design.json').read_bytes())
    files, catalog, places = {}, [], {}

    def put(rel, content):
        name = Path(rel).as_posix()
        require(name not in files,name)
        files[name] = content
    for level in PHYSICAL:
        root = subdir(level)
        put(root/'economic.json',(ROOT/'economic.json').read_bytes())
        for size in SIZES:
            config = settings(size,'base' if level=='strict' else level)
            config['dataset_version'] = VERSION+'_'+level
            put(root/size/'config.json',json_bytes(config))
    for path in development_paths():
        rel = path.relative_to(ROOT)
        hub = path.stem.split('_')[0]
        source = rows(path)
        moved = deepcopy(source)
        site = relocate(moved)
        require(site==design['relocated_sites'][hub] and places.setdefault(hub,site)==site,hub)
        public = 'relocate/'+rel.as_posix()
        body = (PAIRS/public).read_bytes()
        require(digest(body)==locked[public] and body==csv_bytes(moved),path)
        # The relocated site is at least as far from the depot as the closest pre-existing off-site station.
        old = [location(r) for r in source if r['node_type']=='s' and r['node_id']!=site['site']]
        depot, = [location(r) for r in source if r['node_type']=='d']
        radius = min(dist(depot,x) for x in old)
        require(dist(depot,(site['x_km'],site['y_km']))>=radius>0,site)
        for level in PHYSICAL:
            if level=='strict':
                table, content = moved, body
            else:
                table, _ = transform(moved,level)
                prior = level+'/'+rel.as_posix()
                before = rows(PAIRS/prior)
                require(sha(PAIRS/prior)==locked[prior] and len(table)==len(before), prior)
                for x,y in zip(before,table):
                    if x['node_id']==site['site']:
                        x.update(x=f"{site['x_km']:.3f}",y=f"{site['y_km']:.3f}")
                    require(x==y, (level,path,x['node_id']))
                content = csv_bytes(table)
            name = subdir(level)/rel
            put(name,content)
            orders = [r for r in table if r['node_type']=='c']
            catalog.append(dict(case=path.stem,hub=hub,split='development',scenario=level,size=path.parent.name,
                                orders=len(orders),boxes=sum(int(r['container_count']) for r in orders),
                                file=name.as_posix(),sha256=digest(content),parent_sha256=sha(path),
                                relocation_sha256=locked[public],source=rel.as_posix(),site=site['site'],
                                min_original_offsite_km=radius))
    require(len(catalog)==735 and len(places)==5,'Unexpected development split')
    put('case_index.csv',csv_bytes(catalog))
    put('design.json',json_bytes(dict(version=VERSION,parent=RELEASE_SHA256,paired=RELEASE,seed=SEED,
        split='R01-R07',holdout_included=False,levels=PHYSICAL,locations=places,
        rule='Maximize minimum clearance among pairwise midpoints of other sites. Break ties by site IDs.',
        min_radius='Closest original off-site station in each hub',travel='Euclidean km, 0.35 km/min, 1 s ticks')))
    put('checksums.json',json_bytes({k:digest(v) for k,v in files.items()}))
    return files


def materialize(root, check=False):
    files = rebuild()
    if not check:
        root.mkdir(parents=True,exist_ok=False)
        for name,content in files.items():
            path = root/name
            path.parent.mkdir(parents=True,exist_ok=True)
            with path.open('xb') as stream:
                stream.write(content)
    for name,content in files.items():
        require((root/name).read_bytes()==content,name)
    require(set(root.rglob('*.csv'))=={root/k for k in files if k.endswith('.csv')},'Extra case tables')
    return sha(root/'checksums.json')


def strict_network(p, radius):
    """Check both directions, candidate types and travel clocks, including unused warehouses."""
    net, day = p.network, p.operating_policy
    depot = net.depot.id
    sites = set(p.satellites)
    customers = {o.customer for o in p.orders}
    require(depot not in sites|customers and not sites & customers and sites and radius>0
            and set(net.nodes)=={depot}|sites|customers, 'Illegal or virtual node')
    require(net.nodes[depot].type=='d' and all(net.nodes[s].type=='s' for s in sites)
            and all(net.nodes[c].type=='c' for c in customers), 'Node type')
    require(all(o.satellite in sites for o in p.orders) and net.speed==.35, 'Unknown site or speed')
    for s in sites:
        require(p.distance(depot,s)+1e-9>=radius and p.distance(s,depot)+1e-9>=radius
                and p.travel(s,depot)>0 and p.travel(depot,s)>0, ('Invalid depot leg',s))
        for c in customers:
            require(p.distance(s,c)>0 and p.travel(s,c)>0 and p.distance(c,s)>0 and p.travel(c,s)>0,(s,c))
    return depot


def matrices(p, table):
    coords = {r['node_id']:location(r) for r in table}
    require(set(coords)==set(p.network.nodes),'Incomplete matrix')
    clock = p.operating_policy
    lengths, seconds = [], []
    for x in sorted(coords):
        for y in sorted(coords):
            km = dist(coords[x],coords[y])
            tick = clock.ticks(p.network.travel_time(x,y))
            require(isclose(p.distance(x,y),km,abs_tol=1e-9) and
                    isclose(p.network.travel_time(x,y),km/.35,abs_tol=1e-9) and p.travel(x,y)==tick,(x,y))
            lengths.append(p.distance(x,y))
            seconds.append(tick)
    return digest(json_bytes(lengths)),digest(json_bytes(seconds))

def audit_inputs(root):
    six, assignments, variants = [], [], []
    catalog = rows(root/'case_index.csv')
    originals = {x.stem:x for x in development_paths()}
    base_cases = {}
    for item in catalog:
        path = root/item['file']
        name, level = item['case'],item['scenario']
        require(name in originals and item['split']=='development' and sha(path)==item['sha256'],name)
        original = load(originals[name])
        stats = check_case(path,'relocate' if level=='strict' else level,
                           original if level=='strict' else base_cases[name],int(item['orders']))
        require(stats['colocated_sites']==0, name)
        p = load(path)
        radius = float(item['min_original_offsite_km'])
        strict_network(p,radius)
        table = rows(path)
        length, seconds = matrices(p,table)
        if level=='strict':
            base_cases[name] = p
            require(vars(original.fleet)==vars(p.fleet) and original.operating_policy==p.operating_policy
                    and p.satellites==original.satellites, name)
            for o in p.orders:
                old = original.order_map[o.id]
                assignments.append(dict(case=name,order=o.id,customer=o.customer,old=old.satellite,
                                        nearest=o.satellite,old_km=original.distance(old.satellite,o.customer),
                                        km=p.distance(o.satellite,o.customer)))
            for model in range(1,7):
                q = p if model==6 else load(path,model)
                strict_network(q,radius)
                def orders(instance):
                    return [(o.id,o.customer,o.count,o.goods_weight,o.service_time,o.release_time,
                             o.delivery_window,o.pickup_window,o.min_use_time,o.satellite) for o in instance.orders]
                day = q.operating_policy
                require(orders(q)==orders(p) and q.satellites==p.satellites and vars(q.fleet)==vars(p.fleet)
                        and (day.cycle_start,day.cycle_end,day.cleaning_duration)==(25200,111600,900)
                        and matrices(q,table)==(length,seconds) and q.cost_profile.hash==PROFILE
                        and q.free_assignment==(model in (2,4)) and q.reusable==(model>2)
                        and all(q.service(s)==p.service(s)==900 for s in p.satellites),(name,model))
                six.append(dict(case=name,model=model,orders=q.total,candidates=len(q.satellites),
                                nearest_changes=stats['changed_nearest'],e1=q.fleet.e1_count,
                                per_site=q.fleet.e2_per_sat_count,km_hash=length,seconds_hash=seconds,
                                min_km=min(q.distance(q.depot,s) for s in q.satellites),
                                min_seconds=min(q.travel(q.depot,s) for s in q.satellites),
                                rates=q.cost_profile.hash))
        else:
            b = base_cases[name]
            require(all(p.distance(x,y)==b.distance(x,y) and p.travel(x,y)==b.travel(x,y)
                        for x in p.network.nodes for y in p.network.nodes),name)
        variants.append(dict(**stats,level=level,km_hash=length,seconds_hash=seconds))
    require(len(six)==630 and len(assignments)==2695 and len(variants)==735,'Wrong panel')
    report = dict(input_sha256=sha(root/'checksums.json'),six_model_checks=len(six),
                  network_checks=len(variants),orders=len(assignments),unique_orders=len({r['order'] for r in assignments}),
                  nearest_changes=sum(r['old']!=r['nearest'] for r in assignments),
                  min_km=min(r['min_km'] for r in six),min_seconds=min(r['min_seconds'] for r in six),
                  levels=Counter(r['level'] for r in variants))
    require(report['unique_orders']==2695, 'Repeated order')
    return {'checks.json':json_bytes(report),'models.csv':csv_bytes(six),
            'nearest.csv':csv_bytes(assignments),'levels.csv':csv_bytes(variants)}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--root',type=Path,default=DATA)
    parser.add_argument('--build',action='store_true')
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    from .verify_phase8_caps import output_files
    if args.build and args.check:
        parser.error('Choose build or check')
    code=materialize(args.root,not args.build)
    print(code,flush=True)
    files=audit_inputs(args.root)
    output_files(args.folder/'inputs',files,args.check)
    print(files['checks.json'].decode())
