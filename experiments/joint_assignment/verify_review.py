"""Check a fresh export against the supplied file digests and replay all schedules."""
import argparse
from collections import Counter
from math import isclose
from pathlib import Path

from models.common.no_batch.audit import audit_solution
from tools.audit.audit_current_benchmark import audit
from tools.configuration.benchmark import case_paths
from tools.data.build_current_benchmark import digest, read, write
from .common import ARCHIVE, DATA, EPS, PROFILE, assign_six, check_profile, problems, replay


def verify_export(folder, reference):
    check_profile()
    hashes = {path.name: digest(path) for path in folder.iterdir() if path.is_file()}
    if hashes != read(reference)['results']:
        raise ValueError('Export differs from the supplied review package')
    checks = dict(simulated=audit(), jakarta=audit(DATA))
    counts = Counter()
    for path in case_paths(DATA):
        ps = problems(path)
        for m in (1, 3, 5, 6):
            original = read(ARCHIVE / 'selected' / path.stem / f'M{m}.json')
            if original['sha_csv'] != digest(path) or original['profile'] != PROFILE.hash:
                raise ValueError(f'Archived input mismatch: {path}, M{m}')
            replay(ps[m], original['result'])
            counts['archived'] += 1
        exported = read(folder / (path.stem + '.json'))
        for label, item in exported.items():
            if not isinstance(item, dict):
                continue
            for field in ('schedule', 'm4_schedule'):
                if field not in item:
                    continue
                r = item[field]
                if r['model'] == 4 and r['assignment'] == item['assignment']:
                    a = replay(ps[4], r)
                elif r['model'] == 6:
                    # Diagnostic M6 records contain only the physical trips.
                    p = assign_six(ps[6], item['assignment'])
                    a = audit_solution(p, r, repeat=True)
                else:
                    raise ValueError(f'Unexpected model or assignment: {path}, {label}')
                if (not a['valid'] or not a['periodic_replay']['valid']
                        or a['periodic_replay']['cycles'] != 2 or a['minimum_pool_for_schedule'] != item['pool']
                        or not isclose(a['cost']['total'], item['cost'], abs_tol=EPS)
                        or any(not isclose(a['distances'][k], item['distances'][k], abs_tol=EPS)
                               for k in ('e1', 'e2'))):
                    raise ValueError(f'Candidate replay failed: {path}, {label}, {field}')
                counts[f"M{r['model']}"] += 1
    if counts != dict(archived=60, M4=34, M6=55):
        raise ValueError(f'Incomplete schedule set: {counts}')
    return dict(checks=checks, profile=PROFILE.hash, identical_files=len(hashes), two_cycle_replays=counts)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('export', type=Path)
    parser.add_argument('reference', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = verify_export(args.export, args.reference)
    if args.output:
        write(args.output, result)
    print(result)
