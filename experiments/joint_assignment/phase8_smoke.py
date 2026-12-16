"""Development-only integration check. Never count these schedules as formal performance trials."""
import argparse
import json
from pathlib import Path

from models.common.cycle.assignment import input_assignment
from models.common.no_batch import load_instance
from models.common.no_batch.audit import audit_reported_solution
from models.routing.model_6.alns import solve_alns
from tools.configuration.loader import load_routing_case
from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import json_bytes
from . import phase5
from .phase8_inputs import RELEASE_SHA256, SINGLE, development_paths, sha

SEED = 42


def pilot_paths():
    paths = [p for p in development_paths() if p.parent.name == 'small' and p.stem.endswith('_R01')]
    if len(paths) != 5:
        raise ValueError('Expected one seven-order R01 development case per hub')
    return paths


def plan():
    return dict(release=RELEASE_SHA256, seed=SEED, workers=1, scope='integration_only',
                jakarta=[p.stem for p in pilot_paths()], pool_percent=100, strategies=list(phase5.POLICIES),
                seconds_per_strategy=6, controls=sorted(SINGLE), seconds_per_control=2)


def run(folder):
    spec = plan()
    folder.mkdir(parents=True, exist_ok=False)
    (folder / 'plan.json').write_bytes(json_bytes(spec))
    for path in pilot_paths():
        p = phase5.scenario(path)
        seconds = spec['seconds_per_strategy']
        first = phase5.transport_first(p, SEED, seconds)
        runs = {method: phase5.schedule(p, method, SEED, seconds, first if method == 'sequential' else None)
                for method in phase5.POLICIES}
        data = dict(sha256=sha(path), first=first, runs=runs)
        (folder / (path.stem + '.json')).write_bytes(json_bytes(data))
        print(path.stem, [r['result']['info']['status'] for r in runs.values()], flush=True)
    # One feasible route evaluated under both policies isolates the effect of the assignment domain.
    for case in sorted(SINGLE):
        p = load_instance(*load_routing_case(case, model=6))
        if len(p.satellites) != 1:
            raise ValueError(case)
        result = solve_alns(p, max_time=spec['seconds_per_control'], max_iterations=100000, seed=SEED)
        result.pop('audit', None)
        result['assignment'] = input_assignment(p)
        (folder / (case + '.json')).write_bytes(json_bytes(result))
    (folder / 'replay.csv').write_bytes(csv_bytes(verify(folder)))


def replay(case, method, p, r):
    valid = False
    cycles, active = 0, None
    if r['feasible']:
        a = audit_reported_solution(p, r)
        cycles = a['periodic_replay']['cycles']
        valid = a['valid'] and a['periodic_replay']['valid'] and cycles == 2
        if not valid:
            raise ValueError((case, method, a['errors']))
        active = len(set(r['assignment'].values()))
    elif r['info']['status'] != 'NO_SOLUTION_FOUND':
        raise ValueError(r['info'])
    return dict(case=case, strategy=method, seed=SEED, status=r['info']['status'], valid=valid, cycles=cycles,
                objective_mode=p.objective_mode, objective=r['info'].get('objective'),
                currency=p.cost_profile.config['currency'], candidates=len(p.satellites), used_sites=active,
                pool=r.get('container_pool_size'), profile_sha256=p.cost_profile.hash)


def verify(folder):
    if json.loads((folder / 'plan.json').read_bytes()) != plan():
        raise ValueError('Unexpected integration test plan')
    reports = []
    for path in pilot_paths():
        p = phase5.scenario(path)
        saved = json.loads((folder / (path.stem + '.json')).read_bytes())
        if saved['sha256'] != sha(path) or set(saved['runs']) != set(phase5.POLICIES):
            raise ValueError(f'Input or policy mismatch: {path}')
        first = saved['first']['result']
        reports.append(replay(path.stem, 'transport_step', p.with_options(objective='transport'), first))
        inputs = dict(fixed=p.assigned(input_assignment(p)), sequential=p.assigned(first['assignment']), joint=p)
        for method, instance in inputs.items():
            r = saved['runs'][method]['result']
            reports.append(replay(path.stem, method, instance, r))
    for case in sorted(SINGLE):
        p = load_instance(*load_routing_case(case, model=6))
        r = json.loads((folder / (case + '.json')).read_bytes())
        if len(p.satellites) != 1 or r['assignment'] != input_assignment(p):
            raise ValueError(f'Unexpected single-candidate assignment: {case}')
        reports.append(replay(case, 'control_fixed', p, r))
        reports.append(replay(case, 'control_free', p.with_options(free_assignment=True), r))
    return reports


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not args.check:
        run(args.folder)
    records = verify(args.folder)
    if csv_bytes(records) != (args.folder / 'replay.csv').read_bytes():
        raise ValueError('Replay summary differs')
    print('Two-cycle replays:', sum(r['valid'] for r in records), '/', len(records))
