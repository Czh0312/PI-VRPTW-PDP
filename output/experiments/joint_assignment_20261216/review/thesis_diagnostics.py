"""PI-VRPTW-PDP de490dc3 | 只读复核与 15 例分仓构造。Python 3.10+。
在仓库根目录运行 python /path/to/thesis_diagnostics.py 。无需 Gurobi。
可选 --export 指向一个尚不存在的文件夹，导出构造的分仓、路线及两周期重放摘要。
现有求解器与独立审计逻辑均不修改。保留 Python 断言，请勿使用 -O。
"""
from collections import Counter
from dataclasses import replace
from functools import lru_cache
from itertools import permutations, product
from pathlib import Path
import argparse
import csv
import hashlib
import json
import sys

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
DATA = ROOT / "data" / "jakarta"
EXP = ROOT / "output" / "experiments" / "jakarta_single_period_20261215"
PRICES = DATA / "economic_single_period.json"
if not PRICES.exists() or not EXP.is_dir():
    raise SystemExit("请在含 20261215 单期实验的 PI-VRPTW-PDP 仓库根目录运行。")
if not __debug__:
    raise SystemExit("本程序依赖断言，请关闭 Python -O。")

from tools.configuration.loader import load_routing_case
from models.common.cycle import load_instance as batch
from models.common.cycle.audit import audit_solution as audit_batch
from models.common.cycle.state import empty_result
from models.common.cycle.single_batch_cost import attach_single_batch_cost
from models.common.no_batch import load_instance as dynamic, NoBatchInstance
from models.common.no_batch.instance import VERSION
from models.common.no_batch.audit import audit_solution as audit_dynamic

PROFILE = "280c4057c86c24cd66ca644720ee2daf0020f4463f76b8372e404e922bf404ea"
W1, W2, BOX, WASH = 0.6592, 0.19288, 0.28, 0.10


def load(path, m, unify=True):
    cfg, fleet = load_routing_case(path, model=m, use_pool_config=False)
    if unify:
        cfg["economic_config"] = str(PRICES)
    p = (dynamic if m == 6 else batch)(cfg, fleet)
    if unify:
        assert p.cost_profile.hash == PROFILE
    return p


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def audit(p, r):
    a = (audit_dynamic if r["model"] == 6 else audit_batch)(p, r, repeat=True)
    assert a["valid"] and a["periodic_replay"]["valid"], a.get("errors")
    if "cost" in r:
        assert abs(a["cost"]["total"] - r["cost"]["total"]) < 1e-6
    return a


def peak(r, delay):
    # 仅推迟洗净可用时刻。发车、装车、回库时刻全部保持原值。
    changes = Counter()
    for t in r["e1_trips"]:
        for e in t["events"]:
            if e["kind"] == "d":
                changes[t["loading_start"]] += e["quantity"]
            else:
                ready = t["return_complete"] + 900 + delay
                assert ready <= 1860 * 60
                changes[ready] -= e["quantity"]
    cur = high = 0
    for tm in sorted(changes):
        cur += changes[tm]
        high = max(high, cur)
    assert cur == 0
    return high


def archive(paths):
    bnds = {b["case"]: b for b in read(EXP / "bounds.json")}
    print("默认费率指纹 M1–M6", [load(paths[0], m, False).cost_profile.hash[:10] for m in range(1, 7)])
    agg = {m: Counter() for m in (1, 3, 5, 6)}
    K, hist, more = Counter(), Counter(), Counter()
    print("算例  M5分批  M6原箱数/+1秒/+5分钟  禁复用下界减允许复用可行成本(截零)  M6比M5省")
    for path in paths:
        rs, price, lo = {}, {}, {}
        for m, z in agg.items():
            rec = read(EXP / "selected" / path.stem / f"M{m}.json")
            assert rec["sha_csv"] == hashlib.sha256(path.read_bytes()).hexdigest()
            r = rs[m] = rec["result"]
            p = load(path, m, False)
            assert rec["profile"] == p.cost_profile.hash == PROFILE
            a = audit(p, r)
            price[m] = a["cost"]["total"]
            lo[m] = rec["lower"]
            z["cost"] += price[m]
            z["pool"] += r["container_pool_size"]
            z["km1"] += a["distances"]["e1"]
            z["km2"] += a["distances"]["e2"]
            z["trips"] += len(r["e1_trips"])
            z["zero"] += sum(all(p.distance(p.depot, e["site_id"]) < 1e-10 for e in t["events"])
                             for t in r["e1_trips"])
            if m == 1:
                continue
            for trip in r["e2_trips"]:
                ev = trip["events"]
                for j, e in enumerate(ev):
                    if e["kind"] == "d":
                        z["orders"] += 1
                        if j + 1 < len(ev) and ev[j+1]["kind"] == "p" and ev[j+1]["order_id"] == e["order_id"]:
                            z["same_next"] += 1
        sizes = tuple(b["container_demand"] for b in rs[5]["batches"])
        K[len(sizes)] += 1
        peaks = [peak(rs[6], d) for d in (0, 1, 300)]
        assert peaks[0] == rs[6]["container_pool_size"]
        for d, x in zip((0, 1, 300), peaks):
            hist[d] += x
            more[d] += int(x > peaks[0])
        pure_lb = max(0., bnds[path.stem]["unreused6_lb"] - price[6])
        a6 = agg[6]
        a6["strict"] += int(pure_lb > 1e-5)
        a6["value_lb"] += pure_lb
        a6["strict_vs_M5"] += int(price[6] < lo[5] - 1e-5)
        a6["cheaper_vs_M5"] += int(price[6] < price[5] - 1e-5)
        print(path.stem, sizes, peaks, f"{pure_lb:.6f}", f"{price[5]-price[6]:.6f}")
    for m, z in agg.items():
        print(f"M{m}", {k: round(v, 6) for k, v in z.items()})
    print("批次数频次", dict(K), "延迟秒数与箱数合计", dict(hist), "受影响例数", dict(more))
    print("M5/M6 固定路线一级趟费交点",
          round((agg[5]["cost"] - agg[6]["cost"]) / (agg[6]["trips"] - agg[5]["trips"]), 6))


def bits(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask -= bit


def cover(p, sites):
    # 二级最多装两个满箱，删除取件节点、忽略时间窗，做一次/两次配送的最短覆盖。
    # sites 为给定的可启用前置仓集合。下界允许每一对自行挑站。
    c = tuple(o.customer for o in p.orders)
    dist = p.distance

    @lru_cache(None)
    def segment(i,j):
        return min(dist(s, c[i]) + dist(c[j], s) for s in sites) + (dist(c[i], c[j]) if i != j else 0.)

    @lru_cache(None)
    def calc(mask):
        if not mask:
            return 0., ()
        i = next(bits(mask))
        rest = mask ^ (1 << i)
        options = []
        for seq in [(i,)] + [(i, j) for j in bits(rest)]:
            length = segment(seq[0], seq[-1])
            tail, plan = calc(mask ^ sum(1 << k for k in seq))
            options.append((length + tail, (seq,) + plan))
        return min(options)
    return calc


def transport_bounds(p):
    # 一级各闭合趟拼接后跳过重复点，得到经过所有启用仓的闭合巡回。
    # 此下界依赖本组雅加达的欧氏距离、统一费率和二级车两箱容量。
    dep, sites = p.depot, p.satellites
    assert p.total == 7 and abs(p.fleet.e2_volume_cap / p.fleet.container_volume - 2) < 1e-8
    all_orders = (1 << p.total) - 1

    @lru_cache(None)
    def tsp(at, mask):
        if not mask:
            return p.distance(at, dep)
        return min(p.distance(at, sites[j]) + tsp(sites[j], mask ^ (1 << j)) for j in bits(mask))

    bounds = []
    for mask in range(1, 1 << len(sites)):
        subset = tuple(sites[j] for j in bits(mask))
        travel = tsp(dep, mask)
        bound = W1 * travel + W2 * cover(p, subset)(all_orders)[0]
        bounds.append((bound, travel, subset))
    return min(v[0] for v in bounds), min(v[0] for v in bounds if v[1] > 1e-8)


def groups(n):
    # 只枚举一至三次供货，且每次都等上一轮全洗净。它是联模的一个小子集。
    for k in range(1, 4):
        for assignment in product(range(k), repeat=n):
            if len(set(assignment)) == k:
                yield tuple(sum(1 << i for i, a in enumerate(assignment) if a == j) for j in range(k))


def schedule(p, s, match, masks):
    # 所有订单选同一仓。一级车每轮送一次、待本轮收齐再取，下一轮等全部洗净。
    # 二级每条路线装1至2单，每送完一单，等该客户可取后取走，再去下一站。
    d = p.operating_policy
    ready = d.cycle_start
    trucks, vans = [], []
    for step, mask in enumerate(masks):
        plan = match(mask)[1]
        if len(plan) > p.fleet.e2_per_sat_count:
            return None
        depart = ready + d.e1_load_time
        arrival = depart + p.travel(p.depot, s)
        supply = arrival + p.service(s)
        pickup = supply
        for v, job in enumerate(plan):
            best = None
            for seq in permutations(job):
                now, here, actions = supply + d.e2_dispatch_prep_time, s, []
                for i in seq:
                    o = p.orders[i]
                    start = max(now + p.travel(here, o.customer), o.delivery_window[0])
                    take = max(start + o.service_time + o.min_use_time, o.pickup_window[0])
                    if start > o.delivery_window[1] or take > o.pickup_window[1]:
                        break
                    actions.extend([dict(order_id=o.id, kind="d", start=start),
                                    dict(order_id=o.id, kind="p", start=take)])
                    here, now = o.customer, take + o.service_time
                else:
                    end = now + p.travel(here, s) + d.e2_return_unload_time
                    if best is None or end < best[0]:
                        best = end, actions, p.orders[seq[0]].customer
            if best is None:
                return None
            end, actions, first = best
            out = actions[0]["start"] - p.travel(s, first)
            vans.append(dict(trip_id=f"van{step}_{v}", satellite_id=s, vehicle_id=v,
                             loading_start=out-d.e2_dispatch_prep_time, departure=out,
                             events=actions, return_complete=end))
            pickup = max(pickup, end)
        ids = [p.orders[i].id for i in bits(mask)]
        stops = [dict(kind=k, start=t, site_id=s, order_ids=ids, quantity=len(ids))
                 for k, t in (("d", arrival), ("p", pickup))]
        finish = pickup + p.service(s) + p.travel(s, p.depot) + d.depot_return_unload_time
        ready_next = finish + d.cleaning_duration
        if ready_next > d.cycle_end:
            return None
        trucks.append(dict(trip_id=f"truck{step}", vehicle_id=0, loading_start=ready,
                           departure=depart, events=stops, return_complete=finish))
        ready = ready_next
    return trucks, vans


def construct(path, export):
    p, m4 = load(path, 6), load(path, 4)
    lb, away_lb = transport_bounds(p)
    candidates = list(groups(p.total))
    results = {}
    for s in p.satellites:
        same = p.distance(p.depot, s) < 1e-10
        match = cover(p, (s,))
        assigned = {o.customer: s for o in p.orders}
        q = NoBatchInstance(p.network, [replace(o, satellite=s) for o in p.orders],
                            p.operating_policy, p.options, no_work_window=p.no_work_window,
                            economic_config=p.cost_profile.config)
        assert q.cost_profile.hash == m4.cost_profile.hash == PROFILE
        for masks in candidates:
            pool = max(u.bit_count() for u in masks)
            est = (len(masks)*2*p.distance(p.depot, s)*W1 +
                   W2*sum(match(u)[0] for u in masks) + pool*BOX + p.total*WASH)
            key = "hub" if same else "other"
            if len(masks) > 1 and key in results and est >= results[key]["cost"] - 1e-8:
                continue
            result = schedule(q, s, match, masks)
            if result is None:
                continue
            trucks, vans = result
            r = dict(model=6, policy_version=VERSION, e1_trips=trucks, e2_trips=vans)
            a = audit(q, r)
            assert abs(a["cost"]["total"] - est) < 1e-6 and a["minimum_pool_for_schedule"] == pool
            info = dict(site=s, cost=est, pool=pool, waves=[u.bit_count() for u in masks],
                        assignment=assigned, schedule=r, replay=a["periodic_replay"], distances=a["distances"])
            if key not in results or est < results[key]["cost"] - 1e-8:
                results[key] = info
            if len(masks) == 1:
                r4 = empty_result(m4, "one_site_construction")
                r4.update(assignment=assigned, e1_trips=[dict(trucks[0], batch_id="b1")],
                          e2_trips=[dict(t, trip_index=0) for t in vans])
                r4["info"]["status"] = "FEASIBLE"
                attach_single_batch_cost(m4, r4)
                a4 = audit(m4, r4)
                assert abs(a4["cost"]["total"] - est) < 1e-6
                if "m4" not in results or est < results["m4"]["cost"]:
                    results["m4"] = dict(info, schedule=r4, replay=a4["periodic_replay"])
    assert abs(results["m4"]["cost"] - (lb + 7*(BOX+WASH))) < 1e-7
    assert results["hub"]["cost"] < away_lb + BOX + 7*WASH - 1e-7
    out = dict(case=path.stem, transport_lb=lb, any_nonzero_site_transport_lb=away_lb, **results)
    if export:
        (export / (path.stem + ".json")).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(path.stem, f"全局运费界 {lb:.6f} 至少一异址站的运费界 {away_lb:.6f}",
          [(k,v["site"],round(v["cost"],6),v["waves"]) for k,v in results.items()])


    return out


def main_routes(p, sites):
    """两条或一条从总仓出发的最短开放路径，取箱时沿原路折返。"""
    @lru_cache(None)
    def hop(node, mask):
        if not mask:
            return 0., ()
        return min((p.distance(node, sites[i])+cost, (sites[i],)+path)
                   for i in bits(mask)
                   for cost, path in [hop(sites[i], mask ^ (1 << i))])
    all_sites = (1 << len(sites)) - 1
    return min((c1+c2, tuple(x for x in (q1, q2) if x))
               for mask in range(1, all_sites+1, 2)
               for c1, q1 in [hop(p.depot, mask)]
               for c2, q2 in [hop(p.depot, all_sites ^ mask)])


def larger(path, export):
    p, m4 = load(path, 6), load(path, 4)
    d, orders = p.operating_policy, p.orders
    solvers = {s: cover(p, (s,)) for s in p.satellites}
    results, seen = {}, set()
    z = next(s for s in p.satellites if p.distance(p.depot, s) < 1e-10)
    nearest = {o.customer: o.satellite for o in orders}

    @lru_cache(None)
    def local(s, mask, ready):
        """试最短配对和分时段配对。用截止期、最早返回时刻安排二级趟。"""
        by_time = Counter()
        for i in bits(mask):
            by_time[orders[i].delivery_window[0]] |= 1 << i
        plans = []
        for blocks in ([mask], list(by_time.values())):
            if max(v.bit_count() for v in blocks) > 15:
                continue
            parts = [solvers[s](b) for b in blocks]
            plans.append((sum(c for c,_ in parts), sum((seq for _,seq in parts), ())))
        for length, jobs in sorted(plans):
            free = [(ready, 0, i) for i in range(p.fleet.e2_per_sat_count)]
            trips = []
            def urgency(job):
                return min(orders[j].delivery_window[1] for j in job)
            for job in sorted(jobs, key=urgency):
                avail, ntrip, v = min(free)
                best = None
                for seq in permutations(job):
                    time, last, actions = avail+d.e2_dispatch_prep_time, s, []
                    for j in seq:
                        o = orders[j]
                        a = max(time+p.travel(last, o.customer), o.delivery_window[0])
                        b = max(a+o.service_time+o.min_use_time, o.pickup_window[0])
                        if a > o.delivery_window[1] or b > o.pickup_window[1]:
                            break
                        if not actions:
                            out = a - p.travel(s, o.customer)
                        actions.extend([dict(order_id=o.id, kind="d", start=a),
                                        dict(order_id=o.id, kind="p", start=b)])
                        time, last = b+o.service_time, o.customer
                    else:
                        end = time + p.travel(last, s) + d.e2_return_unload_time
                        if best is None or end < best[0]:
                            best = end, out, actions
                if best is None or ntrip >= d.e2_max_trips_per_vehicle:
                    break
                end, out, actions = best
                free[v] = (end+d.e2_turnaround_time, ntrip+1, v)
                trips.append(dict(satellite_id=s, vehicle_id=v, trip_index=ntrip,
                                  loading_start=out-d.e2_dispatch_prep_time, departure=out,
                                  return_complete=end, events=actions))
            else:
                return length, trips
        return None

    @lru_cache(None)
    def paths(sites):
        return main_routes(p, sites)

    def build(waves):
        ready, trucks, vans, km1, km2 = d.cycle_start, [], [], 0., 0.
        for masks in waves:
            length, lines = paths(tuple(sorted(masks)))
            km1 += 2 * length
            finish = ready
            for v, line in enumerate(lines):
                stops, last = [], p.depot
                tm = ready + d.e1_load_time
                endings = {}
                for s in line:
                    tm += p.travel(last, s)
                    ids = [orders[j].id for j in bits(masks[s])]
                    stops.append(dict(site_id=s, start=tm, kind="d", order_ids=ids, quantity=len(ids)))
                    tm += p.service(s)
                    val = local(s, masks[s], tm)
                    if val is None:
                        return
                    km2 += val[0]
                    vans.extend(val[1])
                    endings[s] = max(t["return_complete"] for t in val[1])
                    last = s
                for s in reversed(line):
                    tm = max(tm+p.travel(last, s), endings[s])
                    ids = [orders[j].id for j in bits(masks[s])]
                    stops.append(dict(site_id=s, start=tm, kind="p", order_ids=ids, quantity=len(ids)))
                    tm += p.service(s)
                    last = s
                done = tm + p.travel(last, p.depot) + d.depot_return_unload_time
                trucks.append(dict(trip_id=f"T{len(trucks)}", vehicle_id=v, loading_start=ready,
                                   departure=ready+d.e1_load_time, events=stops, return_complete=done))
                finish = max(finish, done+d.cleaning_duration)
            ready = finish
            if ready > d.cycle_end:
                return
        sizes = [sum(b.bit_count() for b in wave.values()) for wave in waves]
        price = W1 * km1 + W2 * km2 + BOX * max(sizes) + WASH * len(orders)
        return price, sizes, trucks, [dict(t, trip_id=f"V{j}") for j,t in enumerate(vans)]

    def offer(waves, labels, name):
        r = build(waves)
        if r is None:
            return
        cost, sizes, trucks, vans = r
        if name in results and cost >= results[name]["cost"] - 1e-7:
            return
        q = NoBatchInstance(p.network, [replace(o, satellite=labels[o.customer]) for o in orders],
                            p.operating_policy, p.options, no_work_window=p.no_work_window,
                            economic_config=p.cost_profile.config)
        r6 = dict(model=6, policy_version=VERSION, e1_trips=trucks, e2_trips=vans)
        a = audit(q, r6)
        assert abs(a["cost"]["total"] - cost) < 1e-6 and a["minimum_pool_for_schedule"] == max(sizes)
        result = dict(cost=cost, pool=max(sizes), sites=sorted(set(labels.values())), waves=sizes,
                      changed=sum(labels[c] != nearest[c] for c in labels), assignment=labels,
                      schedule=r6, replay=a["periodic_replay"], distances=a["distances"])
        if len(waves) == 1:
            r4 = empty_result(m4, "site_subset_construction")
            r4.update(assignment=labels, e1_trips=[dict(t, batch_id="b1") for t in trucks], e2_trips=vans)
            r4["info"]["status"] = "FEASIBLE"
            attach_single_batch_cost(m4, r4)
            a4 = audit(m4, r4)
            assert abs(a4["cost"]["total"] - cost) < 1e-6
            result["m4_schedule"] = r4
        results[name] = result

    def also_split(masks, labels, label):
        # 各站均试拆出最早或最晚时段的1至2单。仅为受限构造。
        for s, group in masks.items():
            if group.bit_count() < 2:
                continue
            early = [j for j in bits(group) if orders[j].delivery_window[0] <= 600*60]
            late = [j for j in bits(group) if orders[j].delivery_window[0] >= 1080*60]
            for side, jobs in enumerate([early, late]):
                js = sorted(jobs, key=lambda j: p.distance(s, orders[j].customer))
                for k in (1, 2):
                    if k >= group.bit_count() or k > len(js):
                        continue
                    sub = sum(1<<i for i in js[:k])
                    middle = dict(masks)
                    middle[s] ^= sub
                    waves = [middle, {s:sub}] if side else [{s:sub}, middle]
                    offer(waves, labels, label)

    for mask in range(1, 1 << len(p.satellites)):
        sites = tuple(p.satellites[j] for j in bits(mask))
        assignment = tuple(min(sites, key=lambda s: (p.distance(s, o.customer),s)) for o in orders)
        if assignment in seen:
            continue
        seen.add(assignment)
        labels = {o.customer: s for o,s in zip(orders, assignment)}
        masks = Counter()
        for j, s in enumerate(assignment):
            masks[s] |= 1 << j
        offer([masks], labels, "single")
        if z not in masks:
            offer([masks], labels, "other_only")
        also_split(masks, labels, "two")
    # 交叉复用候选。把最佳两轮方案的二级路线原样给 M4，重建一次性供货与集中取回。
    # 这一步防止把新的订单配对误当成联合选仓的独有效果。
    if "two" in results:
        alt = results["two"]
        labels = alt["assignment"]
        vans = [dict(t) for t in alt["schedule"]["e2_trips"]]
        last, slots = {}, Counter()
        for t in sorted(vans, key=lambda tr: tr["departure"]):
            s = t["satellite_id"]
            last[s] = max(last.get(s, 0), t["return_complete"])
            key = s, t["vehicle_id"]
            t["trip_index"] = slots[key]
            slots[key] += 1
        length, lines = paths(tuple(sorted(last)))
        trucks = []
        for v, line in enumerate(lines):
            depart = d.cycle_start + d.e1_load_time
            events, node, tm = [], p.depot, depart
            for kind, sequence in (("d", line), ("p", reversed(line))):
                for s in sequence:
                    tm += p.travel(node,s)
                    if kind == "p":
                        tm = max(tm, last[s])
                    ids = [o.id for o in orders if labels[o.customer] == s]
                    events.append(dict(kind=kind,site_id=s,order_ids=ids,quantity=len(ids),start=tm))
                    node, tm = s, tm+p.service(s)
            trucks.append(dict(trip_id=f"merged{v}",vehicle_id=v,loading_start=d.cycle_start,
                               departure=depart,events=events,
                               return_complete=tm+p.travel(node,p.depot)+d.depot_return_unload_time))
        q = NoBatchInstance(p.network, [replace(o, satellite=labels[o.customer]) for o in orders],
                            p.operating_policy, p.options, no_work_window=p.no_work_window,
                            economic_config=p.cost_profile.config)
        r6 = dict(model=6, policy_version=VERSION, e1_trips=trucks, e2_trips=vans)
        a = audit_dynamic(q, r6, repeat=True)
        if a["valid"] and a["periodic_replay"]["valid"]:
            r4 = empty_result(m4, "merged_waves")
            r4.update(assignment=labels, e1_trips=[dict(t, batch_id="b1") for t in trucks], e2_trips=vans)
            r4["info"]["status"] = "FEASIBLE"
            attach_single_batch_cost(m4, r4)
            a4 = audit(m4, r4)
            assert abs(a4["cost"]["total"] - a["cost"]["total"]) < 1e-6
            results["merged"] = dict(alt, cost=a4["cost"]["total"], pool=p.total, waves=[p.total],
                                     schedule=r6,m4_schedule=r4,replay=a["periodic_replay"],distances=a["distances"])
            if results["merged"]["cost"] < results["single"]["cost"] - 1e-7:
                results["before_merge"] = results["single"]
                results["single"] = results.pop("merged")
    fixed = results["single"]["assignment"]
    masks = Counter()
    for j, o in enumerate(orders):
        masks[fixed[o.customer]] |= 1 << j
    also_split(masks, fixed, "sequential")
    print(path.stem, "分仓候选数", len(seen),
          [(k,v["sites"],round(v["cost"],5),v["waves"],v["changed"]) for k,v in results.items()])
    out = dict(case=path.stem, assignments_tried=len(seen), **results)
    if export:
        (export / (path.stem+".json")).write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding="utf-8")


    return out


def summarize(data, folder):
    header = ["算例","订单数","M1原表","M3原表","M5原表","固定M6原表","固定M6下界",
              "M4统一价构造","M4降幅%相对M3","M4启用仓","M4迁仓订单数","自由分仓M6可行上界",
              "自由M6低于固定M6下界","自由M6启用仓","自由M6分次供货箱数","自由M6实体箱",
              "仅选异址仓的单批可行价","自由M6所有异址参与方案下界_仅7单","M4固定分仓后同类调度构造",
              "M6原表加5分钟所需箱数","原固定M6禁复用下界","是否达到M4全局下界_仅7单"]
    rows = []
    for x in data:
        case = x["case"]
        size = int(case[-3:])
        sm = size == 7
        r = {m: read(EXP / "selected" / case / f"M{m}.json") for m in (1,3,5,6)}
        cost = [r[m]["result"]["cost"]["total"] for m in (1,3,5,6)]
        b = r[6]["lower"]
        a = x["m4" if sm else "single"]
        d = x["hub"] if sm else min((x[k] for k in ("single","two") if k in x),key=lambda u:u["cost"])
        other = x["other" if sm else "other_only"]
        assert len(other["waves"]) == 1
        alt = x["any_nonzero_site_transport_lb"] + BOX + WASH*size if sm else ""
        original = load(DATA / {7:"small",20:"medium",50:"large"}[size] / (case+".csv"),6)
        changed = sum(a["assignment"][o.customer] != o.satellite for o in original.orders)
        same_labels = d["cost"] if sm else min(a["cost"], x.get("sequential", a)["cost"])
        cash_lb = next(v["unreused6_lb"] for v in read(EXP / "bounds.json") if v["case"] == case)
        rows.append([case, size, *cost, b, a["cost"], 100*(1-a["cost"]/cost[1]),
                     " ".join(sorted(set(a["assignment"].values()))),changed,d["cost"],
                     "是" if d["cost"] < b-1e-6 else "否"," ".join(sorted(set(d["assignment"].values()))),
                     "+".join(str(i) for i in d["waves"]),d["pool"],other["cost"],alt,same_labels,
                     peak(r[6]["result"],300),cash_lb,"是" if sm else ""])
    if folder:
        with (folder/"summary.csv").open("w",encoding="utf-8-sig",newline="") as fp:
            writer = csv.writer(fp)
            writer.writerow(header)
            writer.writerows([[round(v,8) if isinstance(v,float) else v for v in line] for line in rows])
    print("以下均按配对合计，非实际营业日总支出")
    for n in (7,20,50,None):
        part = [r for r in rows if not n or r[1] == n]
        print(n or "全部", {header[j]:round(sum(row[j] for row in part),6) for j in (3,4,5,7,10,11,15,16,18,19)},
              "严格改善例数",sum(r[12]=="是" for r in part))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, help="新建目录导出十五组构造，默认只打印")
    opt = parser.parse_args()
    from tools.configuration.benchmark import case_paths  # exclude raw/CS_*_D.csv
    paths = sorted(case_paths(DATA), key=lambda p: (p.stem[-3:], p.stem))
    assert len(paths) == 15
    archive(paths)
    if opt.export:
        opt.export.mkdir(parents=True, exist_ok=False)
    data = []
    for path in paths:
        if path.stem.endswith("_007"):
            data.append(construct(path, opt.export))
        else:
            data.append(larger(path, opt.export))
    summarize(data, opt.export)


if __name__ == "__main__":
    main()
