"""Exhaust all customer assignments, then check the best M6 policies."""
import argparse
import csv
from collections import Counter
from itertools import product
import json
from math import isclose
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from models.common.cycle.instance import Order
from models.common.domain.instance import ProblemInstance
from models.common.domain.node import Customer, Depot, Satellite
from models.common.no_batch import NoBatchInstance
from models.routing.model_6.exact import solve_exact
from tools.configuration.loader import load_json
from tools.data.build_current_benchmark import digest, write
from .bounds import floor
from .common import BOX, DATA, EPS, PROFILE, WASH, assign_six, check_profile, problems, replay, table_csv


def controlled(a=1, b=1.7, gap=240, clean=15):
    """Three customers, two non-colocated satellites. All input times in minutes."""
    cfg = load_json(DATA / 'design.json')
    policy = dict(cfg['operations'], policy_version='no_batch_container_cycle_v1', cleaning_duration=clean)
    nodes = {'D': Depot('D', 0, 0), 'A': Satellite('A', a, 0, 15), 'B': Satellite('B', 0, b, 15)}
    orders = []
    for i, (x, y, ready) in enumerate(((.1, 1.8, 540), (-.1, 1.6, 540), (.2, 1.65, 540+gap)), 1):
        key = f'C{i}'
        delivery, pickup = (ready, ready+3), (ready+65, ready+98)
        nodes[key] = Customer(key, x, y, 1, 5, delivery, pickup)
        orders.append(Order(key, key, 'B', '', 1, 1, tuple(v*60 for v in delivery),
                            tuple(v*60 for v in pickup), 300, 3600, 420*60))
    network = ProblemInstance(nodes, cfg['fleet'], speed=cfg['fleet']['speed'])
    return NoBatchInstance(network, orders, policy, economic_config=PROFILE.config)


def samples():
    # Vary one factor at a time, holding the daily reset rule fixed.
    for name, changes in [
            ('base', {}), ('far_A', dict(a=1.3)), ('gap130', dict(gap=130)),
            ('gap125', dict(gap=125)), ('wash20', dict(gap=130, clean=20)),
            ('far_B', dict(b=2)), ('far_B_gap132', dict(b=2, gap=132)),
            ('far_B_gap135', dict(b=2, gap=135))]:
        yield name, controlled(**changes)

    for path in sorted((DATA / 'small').glob('CS*.csv')):
        p = problems(path)[6]
        # First CSV row in each original time band, not the solver's order-ID sort.
        with path.open(encoding='utf-8-sig', newline='') as f:
            first = {}
            for row in csv.DictReader(f):
                if row['node_type'] == 'c':
                    t = int(row['delivery_ready'])
                    first.setdefault((t >= 840) + (t >= 1080), row['node_id'])
        by_customer = {o.customer: o for o in p.orders}
        orders = [by_customer[first[i]] for i in range(3)]
        yield path.stem[:3], NoBatchInstance(p.network, orders, p.operating_policy,
                                             economic_config=p.cost_profile.config)


def definition(p):
    day = p.operating_policy
    return dict(sites={s: [p.network.nodes[s].x, p.network.nodes[s].y] for s in p.satellites},
                customers=[o.customer for o in p.orders], delivery_windows_min=[
                    [day.minutes(t) for t in o.delivery_window] for o in p.orders],
                clean_min=day.minutes(day.cleaning_duration), profile=p.cost_profile.hash)


def no_reissue_ledger(p, result):
    """Reserve a fresh box per issue. Quarantine washed returns until day end."""
    events = Counter()
    for trip in result['e1_trips']:
        for stop in trip['events']:
            if stop['kind'] == 'd':
                events[trip['loading_start'], 'issue'] += p.boxes(stop['order_ids'])
            else:
                ready = trip['return_complete'] + p.operating_policy.cleaning_duration
                events[ready, 'washed'] += p.boxes(stop['order_ids'])
    unused, held, ledger = p.total, 0, []
    for (tick, kind), q in sorted(events.items()):
        if kind == 'issue':
            unused -= q
        else:
            held += q
        if unused < 0 or unused+held > p.total or tick > p.operating_policy.cycle_end:
            raise ValueError('Invalid non-reissue inventory')
        ledger.append(dict(tick=tick, event=kind, quantity=q, unused=unused, held=held))
    if (unused, held) != (0, p.total):
        raise ValueError('Missing issues or washed returns')
    return ledger


def jobs(p):
    for sites in product(p.satellites, repeat=len(p.orders)):
        assignment = {o.customer: s for o, s in zip(p.orders, sites)}
        fixed = assign_six(p, assignment)
        # With Q separate boxes and free dispatch timing only transport varies.
        yield sites, fixed.with_options(objective='transport', pool_max=p.total)
        for limit in range(p.total, 0, -1):
            yield sites, fixed.with_options(objective='total_cost', pool_max=limit)


def check_native(p, r):
    """Require a closed native gap and independent physical replay.

    This checks a reported status. Physical lower bounds in policy_tables
    separately certify the Jakarta policy optima.
    """
    info = r['info']
    if (info['objective_mode'] != p.objective_mode or info['pool_max'] != p.pool_max
            or info['restricted_trip_domain'] or p.cost_profile.hash != PROFILE.hash):
        raise ValueError('Scenario mismatch')
    if info['status'] == 'INFEASIBLE' and info['proven_infeasible'] and not r['feasible']:
        return None
    if not (r['feasible'] and info['status'] == 'OPTIMAL' and info['proven_optimal']
            and info['bound'] is not None and isclose(info['bound'], info['objective'], abs_tol=EPS)):
        raise ValueError(f'Uncertified subproblem: {info}')
    return replay(p, r)


def solve(folder, seconds):
    folder.mkdir(parents=True, exist_ok=True)
    with ZipFile(folder / 'solutions.zip', 'x', compression=ZIP_DEFLATED) as z:
        for name, p in samples():
            records = []
            print(name, len(p.satellites)**p.total, "assignments", flush=True)
            for sites, sub in jobs(p):
                r = solve_exact(sub, time_limit=seconds, backend='gurobi', seed=42, milp_options={'threads': 1})
                r.pop('audit', None)
                check_native(sub, r)
                item = dict(sites=sites, result=r)
                if sub.objective_mode == 'transport' and r['feasible']:
                    item['no_reissue'] = no_reissue_ledger(sub, r)
                records.append(item)
                if len(records) % 400 == 0:
                    print(name, len(records), flush=True)
            z.writestr(name+'.json', json.dumps(dict(inputs=definition(p), records=records), allow_nan=False))
            print(name, len(records), flush=True)


def best(rows):
    valid = [x for x in rows if x['cost'] is not None]
    if not valid:
        return []
    value = min(x['cost'] for x in valid)
    return sorted((x for x in valid if x['cost'] <= value+EPS), key=lambda x: (x['cost'], x['assignment']))


def compare(rows, cap):
    first = best(x for x in rows if x['mode'] == 'transport')
    if not first:
        raise ValueError('No feasible transport baseline')
    locked = {x['assignment'] for x in first}
    feasible_set = [x for x in rows if x['mode'] == 'total_cost' and x['cap'] == cap]
    seq = best(x for x in feasible_set if x['assignment'] in locked)
    joint = best(feasible_set)
    delta = seq[0]['cost'] - joint[0]['cost'] if seq else None
    status = ('both_infeasible' if not joint else 'feasibility_gain' if not seq
              else 'cost_gain' if delta > EPS else 'tie')
    return dict(case=first[0]['case'], cap=cap, transport_choices='|'.join(sorted(locked)),
                no_reissue_cost=first[0]['cost'] if cap == first[0]['cap'] else None,
                sequential=seq[0]['cost'] if seq else None, joint=joint[0]['cost'] if joint else None,
                saving=delta, status=status, sequential_choice=seq[0]['assignment'] if seq else '',
                joint_choices='|'.join(x['assignment'] for x in joint),
                seq_pool=seq[0]['pool'] if seq else None, joint_pool=joint[0]['pool'] if joint else None)


def third_stop_bound(p, sites):
    """Earliest possible service using one of the first two returns (seconds).

    For controlled cases only: two overlapping morning orders consume the
    entire pool. Let the faster return travel directly, with zero waiting.
    """
    d = p.operating_policy
    early, third = p.orders[:2], p.orders[2]
    clean = min(max(o.delivery_window[0]+o.service_time+o.min_use_time, o.pickup_window[0])
                + o.service_time + p.travel(o.customer, s) + d.e2_return_unload_time
                + p.service(s) + p.travel(s, p.depot) + d.depot_return_unload_time
                + d.cleaning_duration for o, s in zip(early, sites))
    end = sites[2]
    return (clean+d.e1_load_time+p.travel(p.depot, end)+p.service(end)
            + d.e2_dispatch_prep_time+p.travel(end, third.customer))


def mechanism(p, block, sites):
    """2x2 under the same M6 dispatch rules, no binding exogenous pool limit."""
    nearest = '-'.join(min(sites, key=lambda s: (p.distance(s, o.customer), s)) for o in p.orders)
    available = [x for x in block if x['cap'] == p.total]

    def value(mode, fixed):
        winners = best(x for x in available if x['mode'] == mode and (not fixed or x['assignment'] == nearest))
        return winners[0]['cost'] if winners else None

    c00, c10 = value('transport', True), value('transport', False)
    c01, c11 = value('total_cost', True), value('total_cost', False)
    if None in (c00, c10, c01, c11):
        raise ValueError('Incomplete 2x2 comparison')
    if min(c00-c10, c01-c11, c00-c01, c10-c11) < -EPS:
        raise ValueError('Inconsistent optima for nested policies')
    return dict(case=block[0]['case'], nearest=nearest, C00=c00, C01=c01, C10=c10, C11=c11,
                fixed_reuse=c00-c01, free_reuse=c10-c11, interaction=(c10-c11)-(c00-c01))


def require_attainment(rows, *, all_ties=False):
    """Use physical bounds, never an unverified native MILP claim, for Jakarta."""
    winners = best(rows)
    if not winners or any(x['lower'] is None for x in rows):
        raise ValueError('Missing physical bound or incumbent')
    value = winners[0]['cost']
    if min(x['lower'] for x in rows) < value-EPS:
        raise ValueError(f'Cannot certify policy optimum: {winners[0]}')
    if all_ties and any(x['lower'] <= value+EPS and x not in winners for x in rows):
        raise ValueError('Potential additional transport tie')
    return winners


def policy_tables(p, block, sites):
    """Check all optima relevant to the policy contrasts."""
    if len(block) != len(sites)**p.total * (p.total+1):
        raise ValueError('Incomplete candidate domain')
    net = mechanism(p, block, sites)
    if block[0]['case'].startswith('CS'):
        first = require_attainment([r for r in block if r['mode'] == 'transport'], all_ties=True)
        locked = {x['assignment'] for x in first}
        for cap in range(1, p.total+1):
            feasible_set = [x for x in block if x['mode'] == 'total_cost' and x['cap'] == cap]
            require_attainment(feasible_set)
            require_attainment([x for x in feasible_set if x['assignment'] in locked])
        for row in block:
            if row['assignment'] == net['nearest'] and row['cap'] == p.total:
                require_attainment([row])
    return [compare(block, cap) for cap in range(p.total, 0, -1)], net


def check_caps(block, column):
    by_assignment = {}
    for row in block:
        if row['mode'] == 'total_cost':
            by_assignment.setdefault(row['assignment'], {})[row['cap']] = row[column]
    return [key for key, costs in by_assignment.items()
            if any(costs[i] is not None and (costs[i+1] is None or costs[i] < costs[i+1]-EPS)
                   for i in range(1, len(costs)))]


def summarize(folder):
    rows, summary, cases = [], [], {}
    mechanisms, bounds, violations = [], [], {}
    archive = folder / 'solutions.zip'
    secondary = folder / 'recheck.zip'
    previous = folder / 'checks.json'
    sources = [DATA / 'design.json', DATA / 'economic_single_period.json', DATA / 'small/config.json',
               *sorted((DATA / 'small').glob('CS*.csv'))]
    hashes = {str(path.relative_to(DATA)): digest(path) for path in sources}
    if previous.exists():
        saved = load_json(previous)
        if (saved['archive_sha256'] != digest(archive) or saved.get('input_sha256', hashes) != hashes
                or saved.get('recheck_sha256', digest(secondary)) != digest(secondary)):
            raise ValueError('Saved solution archive or scenario inputs differ from the recorded digests')
    with ZipFile(archive) as z, ZipFile(secondary) as reruns:
        for name, p in samples():
            batch = json.loads(z.read(name+'.json'))
            checks = json.loads(reruns.read(name+'.json')) if name.startswith('CS') else {}
            cases[name] = definition(p)
            count = len(p.satellites)**p.total * (1+p.total)
            if batch['inputs'] != cases[name] or len(batch['records']) != count:
                raise ValueError(f'Inputs or enumeration differ for {name}')
            block = []
            for i, ((sites, sub), record) in enumerate(zip(jobs(p), batch['records'])):
                if record['sites'] != list(sites):
                    raise ValueError(f'Wrong assignment for {name}')
                r = record['result']
                a = check_native(sub, r)
                info = r['info']
                transport = sub.objective_mode == 'transport'
                if a and transport and record['no_reissue'] != no_reissue_ledger(p, r):
                    raise ValueError('No-reissue ledger differs')
                fixed = (BOX+WASH)*p.total if transport else 0.
                primary = a['objective']+fixed if a else None
                independent = floor(p, sites, sub.objective_mode, sub.pool_max) if name.startswith('CS') else None
                other = None
                if independent is not None and (primary is None or primary > independent+EPS):
                    retry = checks.pop(str(i))
                    if retry['sites'] != list(sites) or retry['result']['info']['backend'] != 'highs':
                        raise ValueError('Incorrect secondary solve')
                    new = check_native(sub, retry['result'])
                    if new:
                        if transport:
                            no_reissue_ledger(sub, retry['result'])
                        other = new['objective']+fixed
                        if primary is None or other < primary-EPS:
                            a = new
                price = a['objective']+fixed if a else None
                if independent is not None and (price is None or price < independent-EPS):
                    raise ValueError(f'Invalid physical bound: {name}, {sites}')
                lower = independent if independent is not None else (info['bound']+fixed if a else None)
                status = ('BOUNDED' if price is not None and price > lower+EPS else info['status'])
                block.append(dict(case=name, assignment='-'.join(sites), mode=sub.objective_mode,
                                  cap=sub.pool_max, status=status, lower=lower, cost=price,
                                  pool=(p.total if transport else a['minimum_pool_for_schedule']) if a else None,
                                  km1=a['distances']['e1'] if a else None, km2=a['distances']['e2'] if a else None,
                                  gurobi_cost=primary, highs_cost=other, gurobi_runtime_s=info['runtime'],
                                  replayed_cycles=2 if a else 0))
            if checks:
                raise ValueError('Unexpected secondary records')
            violations[name] = check_caps(block, 'gurobi_cost')
            if check_caps(block, 'cost'):
                raise ValueError(f'Non-monotone after secondary solve: {name}, {check_caps(block, "cost")}')
            rows.extend(block)
            compared, net = policy_tables(p, block, p.satellites)
            summary.extend(compared)
            mechanisms.append(net)
            same = {s for s in p.satellites if p.distance(p.depot, s) == 0}
            if same:
                away = [dict(x, case=name+'_away') for x in block if same.isdisjoint(x['assignment'].split('-'))]
                compared, net = policy_tables(p, away, set(p.satellites)-same)
                summary.extend(compared)
                mechanisms.append(net)
            else:
                for row in block:
                    if row['cap'] == 2:
                        earliest = third_stop_bound(p, row['assignment'].split('-'))
                        due = p.orders[2].delivery_window[1]
                        if earliest > due and row['cost'] is not None:
                            raise ValueError('Inconsistent wash-to-delivery timing')
                        bounds.append(dict(case=name, assignment=row['assignment'], earliest_bound_s=earliest,
                                           due_s=due, slack_upper_s=due-earliest, status=row['status']))
    table_csv(folder / 'mechanisms.csv', mechanisms)
    table_csv(folder / 'third_stop.csv', bounds)
    table_csv(folder / 'subproblems.csv', rows)
    table_csv(folder / 'comparison.csv', summary)
    totals = Counter(x['status'] for x in rows)
    write(folder / 'checks.json', dict(archive_sha256=digest(archive), input_sha256=hashes,
                                       recheck_sha256=digest(secondary), raw_cap_violations=violations,
                                       subproblems=totals, cases=cases))
    print(totals)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--seconds', type=float, default=15)
    parser.add_argument('--replay', action='store_true', help='Recheck the saved plans without solving')
    args = parser.parse_args()
    check_profile()
    if not args.replay:
        from .recheck import rerun
        solve(args.folder, args.seconds)
        rerun(args.folder)
    summarize(args.folder)


if __name__ == '__main__':
    main()
