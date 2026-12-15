"""Shared stock thresholds for the two M5 transport relaxations.

A table row represents a *site, witness, direction*. Its j-th entry can
be set to the band weight when the corresponding count is at least j,
and zero otherwise. No integrality or auxiliary optimization is needed.
"""
from math import ceil

from models.common.gurobi_disjunction import check_deadline


class StockEnvelope:
    def __init__(self, problem, model, groups, active, weights):
        self.model = model
        self.groups = groups
        self.active = active
        self.weights = weights
        self.loads = [sum(o.count for o in group) for group in groups]
        self.levels = {}
        fleet = problem.fleet
        # Round upwards so that this never underestimates van capacity.
        limits = [(fleet.e2_volume_cap, fleet.container_volume),
                  (fleet.e2_weight_cap, fleet.container_weight)]
        self.capacity = max(1, min([problem.total] + [ceil(c/v) for c, v in limits if v > 0]))

    def register(self, site, advance, delayed):
        """Use only the prefix of each count needed by the endpoint rows."""
        import gurobipy as gp

        local = [sum(o.count for o in group if o.satellite == site) for group in self.groups]
        for g, load in enumerate(self.loads):
            # Advance is used by the next wave. Delays are used by the
            # previous wave's pickups AND earlier trips entering this wave.
            early = local[g+1] if g+1 < len(local) else 0
            trips = (local[g]+self.capacity-1)//self.capacity
            late = max(local[g-1], min(sum(local[:g]), trips)) if g else 0
            for side, limit, used in ((0, early, advance[g]), (1, late, delayed[g])):
                levels = {}
                self.levels[site, g, side] = levels
                for k in range(1, min(limit, max(self.weights)-load)+1):
                    z = self.model.addVar()
                    levels[k] = z
                    self.model.addConstr(z <= (levels[k-1] if k > 1 else self.active))
                    if load+k > min(self.weights):
                        allowed = gp.quicksum(w for n, w in self.weights.items() if n >= load+k)
                        self.model.addConstr(z <= allowed)
                if levels:
                    self.model.addConstr(gp.quicksum(levels.values()) <= used)

    def add_endpoints(self, site, g, quantity, starts, ends, whole):
        """Count distinct local entries and exits of an order subset."""
        import gurobipy as gp

        cap = self.capacity
        # ceil((q-min(q,b))/cap) drops by one exactly at these thresholds.
        thresholds = range(quantity, 0, -cap)
        trips = len(thresholds)
        if g+1 < len(self.loads):
            late = self.levels[site, g+1, 1]
            if whole or late:
                missed = gp.quicksum(late[k] for k in thresholds if k in late)
                self.model.addConstr(ends + missed >= trips*self.active)
        if g:
            early = self.levels[site, g-1, 0]
            prior = self.levels[site, g, 1]
            if whole or early or prior:
                missed = gp.quicksum(early[k] for k in thresholds if k in early)
                # An entering van without an earlier delivery may instead
                # carry previously picked-up boxes. Each such van ties up
                # at least one distinct box at the current witness.
                through = gp.quicksum(prior[k] for k in range(1, trips+1) if k in prior)
                self.model.addConstr(starts + missed + through >= trips*self.active)

    def truck_levels(self, group, component, witness, direction):
        """A missing visit displaces ALL adjacent orders at every affected site."""
        levels = []
        for site in component:
            q = sum(o.count for o in group if o.satellite == site)
            if q:
                levels.append(self.levels[site, witness, direction][q])
        return levels

    def add_packing(self, deadline):
        """Count claims of at least k boxes and excess above k-1 per claim."""
        import gurobipy as gp

        for g, load in enumerate(self.loads):
            check_deadline(deadline)
            rows = [levels for (_, h, _), levels in self.levels.items() if h == g and levels]
            for k in range(1, max(map(len, rows), default=0)+1):
                # If any claim reaches k, at least k-1 boxes are already
                # committed before counting its tail. Other tails cost
                # at least one more box per step, across both directions.
                if k > 1:
                    tail = gp.quicksum(z for row in rows for j, z in row.items() if j >= k)
                    room = gp.quicksum(max(0, n-load-k+1)*w for n, w in self.weights.items())
                    self.model.addConstr(tail <= room)
                # Round capacity separately at each integer pool size,
                # before taking a weighted average across the band.
                hits = gp.quicksum(row[k] for row in rows if k in row)
                slots = gp.quicksum(max(0, (n-load)//k)*w for n, w in self.weights.items())
                self.model.addConstr(hits <= slots)
