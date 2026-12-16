"""Paper controls shared across cap levels. Reuse the 60 already timed R01 jobs."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import os
from pathlib import Path

from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import json_bytes, digest
from .phase8_caps import PAIRS, PROFILE, SEED, SECONDS, load, plan, require, sha
from .phase8_pilot import PAPER, worker
from .verify_phase8_caps import output_files
from .verify_phase8_pilot import validate


def paper_plan(folder, archive, workers):
    manifest = json.loads((folder/'plan.json').read_bytes())
    require(manifest == plan(manifest['workers']), 'Changed M6 study inputs')
    require(sha(archive/'pilot/plan.json') == '88fd3cc87d988704d7af521ee48f7062ab7faef6b0fc7ec658c3b969415a32ba',
            'Unknown R01 pilot')
    jobs, prior = [], {}
    for r in manifest['tasks']:
        if r['scenario'] not in ('base','mixed') or r['cap'] != r['boxes'] or r['policy'] != 'fixed':
            continue
        for policy in PAPER:
            name = f"{r['scenario']}_{r['case']}_{policy}"
            job = dict(case=r['case'], scenario=r['scenario'], policy=policy, file=r['file'],
                       table_sha256=r['sha256'], seed=SEED, seconds=SECONDS, key=name)
            jobs.append(job)
            if r['case'].endswith('R01'):
                prior[name] = sha(archive/'pilot/routes'/(name+'.json'))
    require(len(prior)==60 and len(jobs)==240, 'Incomplete paper panel')
    return dict(parent=sha(folder/'plan.json'), script=digest(Path(__file__).read_text(encoding='utf8').encode()),
                workers=workers, threads=1, additional_serial_seconds=SECONDS*(len(jobs)-len(prior)),
                archived=prior, jobs=jobs)


def run(folder, archive, workers, resume, check):
    record = paper_plan(folder, archive, workers)
    dest = folder/'paper'
    routes = dest/'routes'
    if resume or check:
        require(json.loads((dest/'plan.json').read_bytes()) == record, 'Paper plan changed')
    else:
        routes.mkdir(parents=True, exist_ok=False)
        (dest/'plan.json').write_bytes(json_bytes(record))
    if not check:
        pending = [j for j in record['jobs'] if j['key'] not in record['archived']
                   and not (routes/(j['key']+'.json')).exists()]
        print(len(pending), 'new paper jobs,', workers, 'workers', flush=True)
        for name in ('OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'OMP_NUM_THREADS'):
            os.environ[name] = '1'
        with ProcessPoolExecutor(max_workers=workers) as pool:
            tasks = [pool.submit(worker, job, routes) for job in pending]
            counts = Counter()
            for i, task in enumerate(as_completed(tasks), 1):
                counts[task.result()] += 1
                if i % 30 == 0:
                    print(i, dict(counts), flush=True)
    table = []
    for j in record['jobs']:
        p, q = load(PAIRS/j['file'], int(j['policy'][1])), load(PAIRS/j['file'])
        require(p.total == q.total and vars(p.fleet) == vars(q.fleet) and p.satellites == q.satellites
                and p.cost_profile.hash == q.cost_profile.hash == PROFILE
                and p.operating_policy.cycle_end == q.operating_policy.vehicle_deadline
                and p.operating_policy.cycle_start == q.operating_policy.cycle_start
                and [(o.id,o.count,o.goods_weight,o.delivery_window,o.satellite) for o in p.orders] ==
                    [(o.id,o.count,o.goods_weight,o.delivery_window,o.satellite) for o in q.orders]
                and all(p.distance(i,k)==q.distance(i,k) for i in q.network.nodes for k in q.network.nodes),
                j['key'])
        archived = j['key'] in record['archived']
        path = (archive/'pilot/routes' if archived else routes)/(j['key']+'.json')
        saved = json.loads(path.read_bytes())
        row = validate(j, saved, p)
        if row['status'] == 'FEASIBLE':
            require(saved['result']['info']['seed'] == SEED, j['key'])
        table.append(dict(**row, archived=archived, sha256=sha(path)))
    columns = list(dict.fromkeys(k for r in table for k in r))
    output_files(dest/'audit', {'runs.csv': csv_bytes(table, columns)}, check)
    print('Paper controls', dict(Counter(r['status'] for r in table)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    run(args.folder, args.archive, args.workers, args.resume, args.check)
