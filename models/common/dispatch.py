"""Departure timing for decoded routes, before scoring and independent replay."""


def delay_departures(problem, result, *, flexible_e1=False):
    """Move waiting before the first stop outside the occupied trip, in place.

    Keep service starts, returns, and the duration of loading unchanged. Later
    preparation cannot violate supply or previous-vehicle readiness. E1 delivery
    departures tied to a batch clock must stay fixed. For no-batch trips, move
    the explicit inventory issue time along with departure.
    """
    for trip in result['e2_trips']:
        first = trip['events'][0]
        customer = problem.order_map[first['order_id']].customer
        _delay(trip, first['start'] - problem.travel(trip['satellite_id'], customer))
    if flexible_e1:
        for trip in result['e1_trips']:
            first = trip['events'][0]
            _delay(trip, first['start'] - problem.travel(problem.depot, first['site_id']))


def _delay(trip, latest):
    slack = latest - trip['departure']
    if slack > 0:
        trip['departure'] = latest
        if 'loading_start' in trip:
            trip['loading_start'] += slack
