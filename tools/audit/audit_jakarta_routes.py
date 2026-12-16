"""Replay the frozen Jakarta feasible schedules against the released CSVs without solving again."""
import argparse
import csv
from hashlib import sha256
import json
from math import isclose
from zipfile import ZipFile

from models.common.cycle import load_instance
from models.common.cycle.audit import audit_solution
from models.common.no_batch import audit_solution as audit_no_batch, load_instance as load_no_batch
from models.common.period_cost import same_period_cost
from tools.configuration.loader import load_routing_case
from tools.data.build_jakarta import ROOT, csv_bytes


def replay(*, failures=None):
    with (ROOT / 'case_index.csv').open(encoding='utf-8', newline='') as handle:
        cases = list(csv.DictReader(handle))
    rows = []
    with ZipFile(ROOT / 'validation/schedules.zip') as archive:
        expected = [f"{c['base_case_id']}/M{m}.json" for c in cases for m in range(1, 7)]
        if sorted(archive.namelist()) != sorted(expected):
            raise ValueError('The schedule archive must contain one entry per case and model')
        for case in cases:
            table = ROOT / case['file']
            checksum = sha256(table.read_bytes()).hexdigest()
            for model in range(1, 7):
                name = f"{case['base_case_id']}/M{model}.json"
                run = json.loads(archive.read(name))
                result = run['solution']
                if run['case_sha256'] != checksum or result['model'] != model:
                    raise ValueError(f'Archived run and current input differ: {name}')
                config, fleet = load_routing_case(table, model=model, use_pool_config=False)
                load, audit = (load_no_batch, audit_no_batch) if model == 6 else (load_instance, audit_solution)
                # These released schedules predate the single-period experiment.
                problem = load({**config, 'economic_config': str(ROOT / 'economic.json')}, fleet)
                checked = audit(problem, result)
                if not checked['valid'] or not checked['periodic_replay']['valid']:
                    if failures is None:
                        raise ValueError(f"Failed replay of {name}: {checked['errors']}")
                    failures[name] = sorted({e['code'] for e in checked['errors']})
                    continue
                cost, boxes = checked['cost'], checked['container_balance']
                returned = int(case['customer_count']) if problem.reusable else 0
                if (boxes['issued'] != int(case['customer_count']) or boxes['returned_to_depot'] != returned
                        or checked['periodic_replay']['cycles'] != 2 or cost['currency'] != 'CNY'
                        or result['economic_profile_hash'] != problem.cost_profile.hash
                        or result['cost_components'] != cost['components']
                        or not same_period_cost(result['cost'], cost)
                        or not isclose(result['info']['objective'], cost['total'])):
                    raise ValueError(f'Box balance or monetary objective differs: {name}')
                rows.append(dict(case_id=case['base_case_id'], model=model, solver=result['solver'],
                                 seed=run['seed'], time_budget_s=run['time_budget_s'], status=result['info']['status'],
                                 delivered=boxes['issued'], returned_to_depot=boxes['returned_to_depot'],
                                 route_valid=1, replayed_cycles=checked['periodic_replay']['cycles']))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument('--write-summary', action='store_true', help='Refresh the CSV only after all replays pass')
    options.add_argument('--diagnose', action='store_true', help='List incompatibilities with current routing rules')
    args = parser.parse_args()
    if args.diagnose:
        failures = {}
        rows = replay(failures=failures)
        print(json.dumps(dict(verified=len(rows), incompatible=failures), indent=2))
        return
    rows = replay()
    data = csv_bytes(rows)
    path = ROOT / 'validation/feasibility.csv'
    if args.write_summary:
        path.write_bytes(data)
    elif path.read_bytes() != data:
        parser.exit(1, 'Released validation table differs from the replayed schedules\n')
    print(f'Verified {len(rows)} feasible schedules, costs and two-cycle replays')


if __name__ == '__main__':
    main()
