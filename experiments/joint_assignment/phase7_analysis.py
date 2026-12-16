"""Break-even calculations on certified paper prices and audited reusable timetables."""
from math import ceil, fsum
from statistics import mean
from typing import NamedTuple

from .common import BOX, EPS, RATES, WASH

PAPER = RATES['single_use_package_price']
BUY = RATES['container_price']
GRID = (.2, .3, .4, .5, .6, .8, 1., 1.5, 2., 2.5, 3., PAPER, 3.5)


class Plan(NamedTuple):
    source: str
    e1: float
    e2: float
    boxes: int

    @property
    def transport(self):
        return self.e1 + self.e2

    def cost(self, q, rent=BOX):
        return self.transport + self.boxes*rent + q*WASH


def days(rate):
    """Whole identical operating periods. No finite life can support a nonpositive rent."""
    return max(1, ceil(BUY/rate-1e-10)) if rate > 1e-12 else None


def cheapest(plans, q, rent=BOX):
    return min(plans, key=lambda x: (x.cost(q, rent), x.boxes, x.source))


def rent_limit(sets, q, bill):
    """Largest common daily rate at which the plan libraries can meet the paper bill."""
    def total(h):
        return fsum(cheapest(plans, q, h).cost(q, h) for plans in sets)
    if total(0) > bill+1e-9:
        return None
    # At least one box is paid in every feasible timetable.
    lo, hi = 0., bill+1.
    for _ in range(60):
        mid = (lo+hi)/2
        if total(mid) <= bill:
            lo = mid
        else:
            hi = mid
    return lo


def metrics(q, papers, cycles):
    """Pooled critical prices. A capacity is never a billed quantity."""
    if not papers or len(papers) != len(cycles) or q <= 0:
        raise ValueError('Expected matched paper and reusable routes')
    if any(p.boxes for p in papers) or any(not 1 <= p.boxes <= q for p in cycles):
        raise ValueError('Invalid packaging volumes')
    count = len(papers)
    units = q*count
    stock = sum(p.boxes for p in cycles)
    tp = fsum(p.transport for p in papers)
    tr = fsum(p.transport for p in cycles)
    paper = tp + PAPER*units
    cycle = tr + BOX*stock + WASH*units
    diff = paper-cycle
    price = (cycle-tp)/units
    rent = (paper-tr-WASH*units)/stock
    wash = (paper-tr-BOX*stock)/units
    if abs(diff-units*(PAPER-price)) > EPS or abs(diff-stock*(rent-BOX)) > EPS:
        raise ValueError('Inconsistent break-even point')
    return dict(paper=paper/count, reusable=cycle/count, saving=diff/count, saving_pct=100*diff/paper,
                per_order=diff/units, paper_transport=tp/count, reusable_transport=tr/count,
                extra_transport=(tr-tp)/count, boxes=stock/count, turns=units/stock,
                paper_star=price, transport_per_order=(tr-tp)/units, box_per_order=BOX*stock/units,
                wash_per_order=WASH, rent_star=rent if rent >= 0 else None,
                life_periods=days(rent), wash_star=wash if wash >= 0 else None,
                loss_pct=min(100., 100*diff/(BUY*units)) if diff >= 0 else None)


def summarize(q, cap, inputs):
    """Only report a five-hub total if all five hubs are covered."""
    good = [(p, options, lb) for p, options, lb in inputs if options]
    cycles = [cheapest(opts, q) for p, opts, lb in good]
    prices = [metrics(q, [p], [r])['paper_star'] for (p, _, _), r in zip(good, cycles)]
    wins = sum(x < PAPER-EPS/q for x in prices)
    losses = sum(x > PAPER+EPS/q for x in prices)
    row = dict(hubs=len(inputs), found=len(good), cheaper=wins, dearer=losses, tied=len(good)-wins-losses,
               no_route=len(inputs)-len(good))
    out, extra = {}, {}
    if len(good) == len(inputs):
        papers = [p for p, _, _ in good]
        out = metrics(q, papers, cycles)
        if any(p.boxes > cap for _, opts, _ in good for p in opts):
            raise ValueError('Cap exceeded')
        bill = fsum(p.transport+q*PAPER for p in papers)
        rate = rent_limit([x for _, x, _ in good], q, bill)
        extra.update(paper_star_lower=mean((lb-p.transport)/q for p, _, lb in good),
                     paper_star_min=min(prices), paper_star_max=max(prices),
                     reselect_rent=rate, reselect_life=days(rate) if rate is not None else None)
        if out['rent_star'] is not None and (rate is None or rate+EPS < out['rent_star']):
            raise ValueError('Reselection lost a feasible option')
    return dict(**row, **out, **extra)


def life_check(q, group):
    """Bound the minimum number of identical days using the physical stock floor."""
    demand = q*len(group)
    boxes = sum(n for n, _, _ in group)
    paper = fsum(p.transport+PAPER*q for n, p, plans in group)
    # Even without extra transport, the most spendable amount per box is
    # (paper price - unavoidable washing) times orders per physical box.
    upper = (PAPER-WASH)*demand/boxes
    sets = [plans for n, p, plans in group]
    rate = rent_limit(sets, q, paper)
    first = days(rate) if rate is not None else None
    if rate is not None and rate > upper+EPS:
        raise ValueError('Inconsistent stock or transport floor')
    cost = fsum(cheapest(opts, q, BUY/first).cost(q, BUY/first) for opts in sets) if first else None
    return dict(min_stock_sum=boxes, one_day_excess_lower=BUY*boxes-(PAPER-WASH)*demand,
                rate_upper=upper, min_periods_lower=days(upper), feasible_rate=rate, periods_found=first,
                certified=first is not None and first == days(upper), paper_sum=paper, cost_at_found=cost)


def price_grid(key, q, inputs):
    for price in GRID:
        delta = [p.transport+price*q-cheapest(opts, q).cost(q) if opts else None for p, opts, lb in inputs]
        yield dict(**key, paper_price=price, cheaper=sum(x is not None and x > EPS for x in delta),
                   dearer=sum(x is not None and x < -EPS for x in delta),
                   tied=sum(x is not None and abs(x) <= EPS for x in delta), no_route=delta.count(None),
                   saving_per_hub=mean(delta) if None not in delta else None)
