"""A separate, untimed library of feasible upper bounds within each assignment policy."""
import argparse
from collections import Counter
import json
from math import isclose
from pathlib import Path

from models.common.no_batch.audit import audit_solution
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import rows, json_bytes
from .common import EPS
from .phase8_caps import PAIRS, first_path, load, require, sha
from .phase8_cap_analysis import partitions, compared, aggregate
from .verify_phase8_caps import output_files


def library(folder):
    records = rows(folder/'results/runs.csv')
    tasks = {r['key']:r for r in json.loads((folder/'plan.json').read_bytes())['tasks']}
    hashes = json.loads((folder/'audit/sources.json').read_bytes())
    for tags, group in partitions(records, ('case','scenario','hub','orders','boxes')):
        job = tasks[group[0]['key']]
        base = load(PAIRS/job['file'])
        path = first_path(folder, job)
        require(sha(path)==hashes[path.relative_to(folder).as_posix()], path)
        locked = json.loads(path.read_bytes())['result'].get('assignment')
        for name, block in partitions(group, ('policy',)):
            policy = name['policy']
            if policy == 'sequential' and locked:
                p = base.assigned(locked)
            else:
                p = base.with_options(free_assignment=policy=='joint')
            previous = float('inf')
            for target in sorted(block, key=lambda r: int(r['cap'])):
                cap = int(target['cap'])
                choices = [r for r in block if r['status']=='FEASIBLE' and int(r['pool']) <= cap]
                entry = dict(**tags, **name, pct=target['pct'], cap=cap, raw=target['objective'],
                             source=None, source_pct=None, objective=None, pool=None, result='unresolved')
                if choices:
                    ref = min(choices, key=lambda r: (float(r['objective']), r!=target, int(r['pool'])))
                    cost = float(ref['objective'])
                    require(cost<=previous+EPS, target['key'])
                    previous = cost
                    if ref == target:
                        effect = 'retained'
                    else:
                        source = 'routes/'+ref['key']+'.json'
                        require(sha(folder/source)==hashes[source], source)
                        saved = json.loads((folder/source).read_bytes())
                        solution = saved['result']
                        require(policy!='sequential' or locked==solution['assignment'], source)
                        a = audit_solution(p.with_options(pool_max=cap), solution)
                        require(a['valid'] and a['periodic_replay']['cycles']==2
                                and a['periodic_replay']['valid'] and a['minimum_pool_for_schedule']==int(ref['pool'])
                                and isclose(a['objective'],cost,abs_tol=EPS), source)
                        effect = ('filled' if not target['objective'] else
                                  'improved' if cost < float(target['objective'])-EPS else 'tie')
                    entry.update(source=ref['key'], source_pct=ref['pct'], objective=cost,
                                 pool=ref['pool'], result=effect)
                yield entry


def compare(records):
    for tags, block in partitions(records, ('case','scenario','hub','orders','boxes','pct','cap')):
        methods = {r['policy']:r for r in block}
        for key in ('sequential','fixed'):
            yield dict(**tags, reference=key, **compared(methods[key],methods['joint']))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    records = list(library(args.folder))
    pairs = list(compare(records))
    require(len(records)==2520 and len(pairs)==1680, 'Incomplete cap groups')
    counts = Counter(r['result'] for r in records)
    files = {'library.csv': csv_bytes(records), 'pairs.csv': csv_bytes(pairs),
             'summary.csv': csv_bytes(list(aggregate(pairs, ('scenario','pct','reference')))),
             'checks.json': json_bytes(counts)}
    output_files(args.folder/'supplement', files, args.check)
    print(dict(counts))
