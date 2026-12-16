"""Shared single-period scenario, customer projection and schedule checks."""
import csv
from math import isclose

from models.common.cycle import load_instance
from models.common.cycle.audit import audit_solution as audit_batch
from models.common.no_batch import load_instance as load_six
from models.common.no_batch.audit import audit_solution as audit_six
from models.common.period_cost import JointCostProfile, same_period_cost
from tools.configuration.loader import PROJECT_ROOT, load_json, load_routing_case

DATA = PROJECT_ROOT / 'data/jakarta'
ARCHIVE = PROJECT_ROOT / 'output/experiments/jakarta_single_period_20261215'
PROFILE = JointCostProfile(load_json(DATA / 'economic_single_period.json'))
RATES = PROFILE.rates
K1 = RATES['e1_distance_cost_per_km']
K2 = RATES['e2_distance_cost_per_km']
BOX = RATES['container_pool_cost_per_period']
WASH = RATES['cleaning_cost_per_return']
EPS = 1e-6


def check_profile():
    # The bounds and no-reissue counterfactual depend on the archived tariffs.
    if PROFILE.hash != load_json(ARCHIVE / 'audit.json')['profile']:
        raise ValueError('Expected the archived Jakarta single-period profile')


def problems(table):
    result = {}
    for model in range(1, 7):
        cfg, fleet = load_routing_case(table, model=model, use_pool_config=False)
        p = (load_six if model == 6 else load_instance)(cfg, fleet)
        day = p.operating_policy
        if (p.cost_profile.hash != PROFILE.hash or day.time_tick_seconds != 1
                or (day.cycle_start, day.cycle_end, day.cleaning_duration) != (25200, 111600, 900)):
            raise ValueError(f'Pricing or calendar mismatch: {table}, M{model}')
        result[model] = p
    return result


def assign_six(base, assignment):
    return base.assigned(assignment)


def replay(p, r):
    audit = (audit_six if p.model_number == 6 else audit_batch)(p, r, repeat=True)
    repeat = audit['periodic_replay']
    if not audit['valid'] or not repeat['valid'] or repeat['cycles'] != 2:
        raise ValueError(f"M{p.model_number} replay failed: {audit['errors'][:3]}")
    boxes = audit['container_balance']
    if (r['model'] != p.model_number or r['economic_profile_hash'] != p.cost_profile.hash
            or boxes['issued'] != p.total or boxes['returned_to_depot'] != (p.total if p.reusable else 0)
            or not same_period_cost(r['cost'], audit['cost'])
            or not isclose(r['info']['objective'], audit['objective'], abs_tol=EPS)
            or (p.model_number == 6 and r['container_pool_size'] != audit['minimum_pool_for_schedule'])):
        raise ValueError('Schedule, inventory or cost mismatch')
    return audit


def table_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator='\n')
        writer.writeheader()
        for row in rows:
            writer.writerow({k: round(x, 9) if isinstance(x, float) else x for k, x in row.items()})
