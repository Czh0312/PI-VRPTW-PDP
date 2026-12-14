"""Shared per-period prices for routing objectives and independent audits."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math

from tools.configuration.loader import BENCHMARK_ROOT, DATASET_ECONOMIC_FILENAME, load_json
from models.common.cycle.policy import nonnegative, integer

DEFAULT_ECONOMIC_CONFIG = str(BENCHMARK_ROOT / DATASET_ECONOMIC_FILENAME)

RATE_FIELDS = (
    'distance_scale_to_km', 'container_pool_cost_per_period',
    'e1_distance_cost_per_km', 'e2_distance_cost_per_km',
    'e1_work_cost_per_minute', 'e2_work_cost_per_minute',
    'e1_vehicle_cost_per_cycle', 'e2_vehicle_cost_per_cycle',
    'e1_trip_cost', 'e2_trip_cost', 'cleaning_cost_per_return',
    'tracking_cost_per_use', 'container_price',
)
PAPER_RATE_FIELDS = ('single_use_package_price', 'single_use_disposal_cost_per_package')

CALIBRATED_UNITS = {
    'distance_scale_to_km':'km/matrix_unit',
    'container_pool_cost_per_period':'CNY/container/evaluation_period',
    'e1_distance_cost_per_km':'CNY/km', 'e2_distance_cost_per_km':'CNY/km',
    'e1_work_cost_per_minute':'CNY/occupied_vehicle_minute',
    'e2_work_cost_per_minute':'CNY/occupied_vehicle_minute',
    'e1_vehicle_cost_per_cycle':'CNY/activated_vehicle/evaluation_period',
    'e2_vehicle_cost_per_cycle':'CNY/activated_vehicle/evaluation_period',
    'e1_trip_cost':'CNY/trip', 'e2_trip_cost':'CNY/trip',
    'cleaning_cost_per_return':'CNY/returned_container_use',
    'tracking_cost_per_use':'CNY/container_issue',
    'container_price':'CNY/container', 'container_lifetime_uses':'uses/container',
    'single_use_package_price':'CNY/package', 'single_use_disposal_cost_per_package':'CNY/package',
}


class JointCostProfile:
    def __init__(self, config):
        self.config = deepcopy(config)
        if config.get('cost_basis') != 'disjoint_distance_time_fixed':
            raise ValueError('Expected disjoint_distance_time_fixed cost basis')
        for key in ('currency', 'source_type', 'description', 'price_basis',
                    'evaluation_period', 'pool_cost_basis', 'work_time_basis'):
            if not isinstance(config.get(key), str) or not config[key].strip():
                raise ValueError(f'Missing cost metadata: {key}')
        if config['work_time_basis'] != 'occupied_route_minutes':
            raise ValueError('Only occupied_route_minutes work costs are implemented')
        if config['pool_cost_basis'] not in ('rental', 'owned_capital_charge', 'synthetic_pool_charge'):
            raise ValueError('Unsupported pool_cost_basis; purchase depreciation is not a pool holding cost')
        self.rates = {key: nonnegative(config.get(key), key) for key in RATE_FIELDS}
        for key in PAPER_RATE_FIELDS:
            if key in config:
                self.rates[key] = nonnegative(config[key], key)
        if self.rates['distance_scale_to_km'] <= 0:
            raise ValueError('distance_scale_to_km must be positive and justified')
        self.lifetime = config.get('container_lifetime_uses')
        if self.lifetime is not None:
            self.lifetime = integer(self.lifetime, 'container_lifetime_uses', 1)
        # A separately specified wear fee is independent of purchase-price
        # depreciation. Older profiles retain their price/lifetime formula.
        self.wear_cost_per_use = (self.rates['container_price']/self.lifetime
                                  if self.lifetime else 0.0)
        if 'container_wear_cost_per_use' in config:
            if self.lifetime is not None:
                raise ValueError('Choose explicit wear cost or price/lifetime depreciation, not both')
            self.wear_cost_per_use = nonnegative(config['container_wear_cost_per_use'],
                                                 'container_wear_cost_per_use')
        if config['source_type'] == 'synthetic_mechanism':
            if config['currency'] != 'synthetic_units':
                raise ValueError('Synthetic mechanism prices must use synthetic_units')
        elif config['source_type'] not in ('public_proxy_scenario', 'calibrated'):
            raise ValueError('Declare synthetic_mechanism, public_proxy_scenario or calibrated source_type')
        elif config['pool_cost_basis'] == 'synthetic_pool_charge':
            raise ValueError('Synthetic pool charge cannot be a monetary calibrated coefficient')
        included = config.get('rental_includes', [])
        if not isinstance(included, list) or any(k not in ('wear', 'cleaning', 'tracking') for k in included):
            raise ValueError('Invalid rental_includes')
        if included and config['pool_cost_basis'] != 'rental':
            raise ValueError('rental_includes requires rental pool cost basis')
        if 'wear' in included and (self.lifetime is not None or self.wear_cost_per_use):
            raise ValueError('Rental-included wear cannot be depreciated again')
        for item, key in (('cleaning', 'cleaning_cost_per_return'), ('tracking', 'tracking_cost_per_use')):
            if item in included and self.rates[key]:
                raise ValueError(f'Rental-included {item} cannot be charged twice')
        self.evidence = None
        if config.get('evidence_file'):
            self.evidence = load_json(config['evidence_file'])
        if config['source_type'] == 'calibrated':
            if (config['currency']!='CNY' or not self.evidence
                    or self.evidence.get('model')!=6
                    or self.evidence.get('ready_for_calibrated_CNY_optimization') is not True):
                raise ValueError('Calibrated profile requires a ready evidence register')
            entries = self.evidence.get('parameter_register', {})
            checked = RATE_FIELDS + (('container_lifetime_uses',) if self.lifetime is not None else ())
            checked += tuple(key for key in PAPER_RATE_FIELDS if key in config)
            units = dict(CALIBRATED_UNITS)
            values = dict(self.rates, container_lifetime_uses=self.lifetime)
            if 'container_wear_cost_per_use' in config:
                checked += ('container_wear_cost_per_use',)
                units['container_wear_cost_per_use'] = 'CNY/container_issue'
                values['container_wear_cost_per_use'] = self.wear_cost_per_use
            for key in checked:
                record = entries.get(key, {})
                value = values[key]
                if (record.get('calibrated_value') != value or record.get('unit') != units[key]
                        or record.get('applicability') not in ('matched_empirical', 'matched_public_reference', 'explicit_exclusion')
                        or (record['applicability'] != 'explicit_exclusion' and not record.get('sources'))):
                    raise ValueError(f'Uncalibrated or mismatched evidence coefficient: {key}')
                if record['applicability'] == 'explicit_exclusion' and (value != 0 or not record.get('reason')):
                    raise ValueError(f'Explicit exclusion must justify zero cost: {key}')
                if any(s not in self.evidence.get('sources', {}) for s in record.get('sources', [])):
                    raise ValueError(f'Unknown evidence source for {key}')
                for sid in record.get('sources', []):
                    source = self.evidence['sources'][sid]
                    if (any(not isinstance(source.get(k),str) or not source[k].strip()
                            for k in ('title','publisher','url','checked_on','verification'))
                            or not source['url'].startswith(('https://','http://'))):
                        raise ValueError(f'Incomplete source metadata: {sid}')
        self.hash = _hash(self.config)
        self.evidence_hash = _hash(self.evidence) if self.evidence is not None else None

    def constant_cost(self, total, *, returned=None):
        if returned is None:
            returned = total
        values = dict(cleaning=returned*self.rates['cleaning_cost_per_return'],
                      tracking=total*self.rates['tracking_cost_per_use'])
        values['container_wear'] = total*self.wear_cost_per_use
        return values

    @property
    def charges_work(self):
        return self.rates['e1_work_cost_per_minute'] > 0 or self.rates['e2_work_cost_per_minute'] > 0

    def period_components(self, *, distances, working_minutes, vehicles, trips,
                          pool, issued, returned, reusable=True):
        """Use the same rates for audited quantities and linear solver expressions."""
        if reusable:
            parts = dict(container_pool=pool*self.rates['container_pool_cost_per_period'])
        else:
            parts = dict(single_use_purchase=issued*self.rates['single_use_package_price'],
                         single_use_disposal=issued*self.rates.get('single_use_disposal_cost_per_package', 0))
        for layer in ('e1', 'e2'):
            parts[layer+'_distance'] = (distances[layer]
                *self.rates['distance_scale_to_km']*self.rates[layer+'_distance_cost_per_km'])
            parts[layer+'_work'] = working_minutes[layer]*self.rates[layer+'_work_cost_per_minute']
            parts[layer+'_vehicles'] = vehicles[layer]*self.rates[layer+'_vehicle_cost_per_cycle']
            parts[layer+'_trips'] = trips[layer]*self.rates[layer+'_trip_cost']
        if reusable:
            parts.update(self.constant_cost(issued, returned=returned))
        return parts

    def evaluate(self, physical_audit, pool, *, reusable=True):
        """Price independently replayed quantities."""
        layers = ('e1', 'e2')
        balance = physical_audit['container_balance']
        parts = self.period_components(
            distances=physical_audit['distances'], working_minutes=physical_audit['time_metrics']['working_minutes'],
            vehicles={layer: physical_audit[layer+'_vehicle_count'] for layer in layers},
            trips={layer: physical_audit[layer+'_trip_count'] for layer in layers},
            pool=pool, issued=balance['issued'], returned=balance['returned_to_depot'], reusable=reusable)
        return dict(total=sum(parts.values()), components=parts, currency=self.config['currency'],
                    initial_pool_investment=(pool*self.rates['container_price']
                        if reusable and self.config['pool_cost_basis']!='rental' else 0.0),
                    cost_basis=self.config['cost_basis'], source_type=self.config['source_type'],
                    price_basis=self.config['price_basis'], evaluation_period=self.config['evaluation_period'],
                    work_time_basis=self.config['work_time_basis'], economic_profile_hash=self.hash,
                    evidence_hash=self.evidence_hash,
                    limitation='Occupied route time excludes inter-trip idle payroll; investment is separate.')


def same_period_cost(saved, current):
    """Keep components and metadata exact, tolerating only sum roundoff.

    Python versions can sum the same nonnegative components differently.
    Allow at most one unit in the last place per addition in the total.
    """
    if not isinstance(saved, dict) or type(saved.get('total')) not in (int, float):
        return False
    total = current['total']
    tolerance = len(current['components']) * math.ulp(total)
    return (abs(saved['total'] - total) <= tolerance
            and {**saved, 'total': total} == current)


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    allow_nan=False, separators=(',', ':')).encode()).hexdigest()
