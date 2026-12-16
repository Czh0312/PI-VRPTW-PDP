"""Locked phase 8 inputs. Experiment entry points default to the development set."""
from collections import Counter
from hashlib import sha256
import json

from models.common.no_batch import load_instance
from tools.configuration.benchmark import case_paths
from tools.configuration.loader import BENCHMARK_ROOT, load_routing_case
from tools.data.build_jakarta_v2 import ROOT, rows

RELEASE_SHA256 = '7f2a5dd996fc827d54578a7a4eb75bb770e797eaa001cc8ba84681e3a0ca6405'
SINGLE = {'S01', 'S06', 'S08', 'M03', 'M05', 'M07'}


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def locked_files(root=ROOT):
    lock = root / 'checksums.json'
    if sha(lock) != RELEASE_SHA256:
        raise ValueError('Unexpected Jakarta v2 release')
    return json.loads(lock.read_bytes())


def development_paths(root=ROOT):
    """Allow-list development inputs only. Do not discover cases via directory globbing."""
    files = locked_files(root)
    for name in ('development.csv', 'economic.json', 'design.json'):
        if sha(root / name) != files[name]:
            raise ValueError(f'Changed development input: {name}')
    paths = []
    for row in rows(root / 'development.csv'):
        path = root / row['file']
        if (row['split'] != 'development' or not 1 <= int(row['replicate']) <= 7
                or sha(path) != files[row['file']] or row['sha256'] != files[row['file']]):
            raise ValueError(f'Not a locked development case: {path}')
        paths.append(path)
    for folder in {p.parent for p in paths}:
        if sha(folder / 'config.json') != files[f'{folder.name}/config.json']:
            raise ValueError(f'Changed fleet or operations: {folder}')
    if len(set(paths)) != len(paths) or len(paths) != 105:
        raise ValueError('Unexpected development set')
    return paths


def simulated_cases():
    """Classify by candidate count before solving. Actual activation is a route result."""
    cases = []
    for path in case_paths(BENCHMARK_ROOT):
        cfg, fleet = load_routing_case(path, model=6)
        p = load_instance(cfg, fleet)
        candidates = len(p.satellites)
        sole = candidates == 1
        if sole != (path.stem in SINGLE) or p.cost_profile.config['currency'] != 'synthetic_units':
            raise ValueError(f'Simulation control mismatch: {path}')
        if sole:
            only = {o.customer: p.satellites[0] for o in p.orders}
            locked = p.with_options(free_assignment=True).assigned(only)
            if locked.orders != p.orders or locked.cost_profile.hash != p.cost_profile.hash:
                raise ValueError(f'Unique assignment did not reduce to fixed input: {path}')
        cases.append(dict(base_case_id=path.stem, size=path.parent.name, orders=len(p.orders),
                          candidates=candidates, nearest_sites=len({o.satellite for o in p.orders}),
                          study='single_candidate' if sole else 'assignment',
                          e1_vehicles=p.fleet.e1_count, e2_per_site=p.fleet.e2_per_sat_count,
                          e1_kg=p.fleet.e1_weight_cap, e2_kg=p.fleet.e2_weight_cap,
                          e1_volume=p.fleet.e1_volume_cap, e2_volume=p.fleet.e2_volume_cap,
                          currency=p.cost_profile.config['currency'], profile_sha256=p.cost_profile.hash,
                          table_sha256=sha(path), config_sha256=sha(path.with_name('config.json'))))
    if Counter(c['study'] for c in cases) != {'single_candidate': 6, 'assignment': 21}:
        raise ValueError('Expected the 27 simulated controls')
    return cases
