"""Which units are on: a least-cost commitment schedule for one day.

Clearing an interval takes each unit's status as given. `commit` decides it: hour by hour, which units are on, so that
the day's demand and reserves are covered at the lowest cost of starting units, running them at their minimum and
dispatching them above it. It is an optimisation and nothing else: no unit is on or off because of what it did on
other days.

    schedule = opensced.commit(units, system)            # two tables in, on/off by unit and hour out
    inputs2 = opensced.apply_schedule(inputs, schedule)  # one interval's Inputs with that on/off in place of its own

A market's clear_day(day, commit=True) builds the two tables from the day's files, solves and applies the schedule to
every interval. Call `commit` yourself for a fleet or a demand that is not the one in the files.

The schedule is hourly. One hour of it holds:

    energy       units on at their minimum + dispatch above it on their offer steps + wind and solar - curtailment
                 + battery discharge - battery charge - flexible load served + shortage - surplus = demand
    plants       a plant with several configurations (a combined cycle) has at most one on; starts, stops and
                 minimum times are the plant's
    min times    a plant that starts stays on for min_on hours; one that stops stays off for min_off hours
                 An hour the data takes the whole plant out (available False) counts for neither: the plant may
                 come back as soon as it is available again
    reserves     every product is covered by units that are on (up to cap_<product>), units that are off and can give
                 it from there (offline_<product>), and batteries, which need energy behind what they give.
                 Energy and reserves share a unit's room between minimum and maximum
    batteries    one fleet: power, energy and efficiency. Charging stores efficiency x energy. With a `storage`
                 table the fleet sells and buys on its own offers, as every unit does; without one it discharges at
                 battery_cost and charges whenever that lowers the day's cost
    lines        with a `network`, each line limit of the hour holds: the flow moves by shift factor x what a unit
                 (or the battery fleet) does differently from the output the flow was measured at. Going over costs
                 the limit's price per MW
    inside the   the hour's highest demand net of wind and solar (net_peak) must be coverable by the units that are
    hour         on, at their maximum, plus battery power with half an hour of energy behind it. Without it the
                 schedule plans on the hour's average wind and solar and switches units off on the hour in which
                 the sun rises, before it has risen

The horizon is the day plus `look` more hours (the day's first hours again), so the day does not end with everything
switched off.

The two tables. `units`, one row per unit and hour:

    unit, hour       hour is the clock hour, 0 to 23
    low, high        MW at minimum and maximum output
    price_1 ...      $/MWh on equal steps of output between low and high (any number of steps, the same for all)
    min_cost         $/MWh of output at `low`. Default: price_1
    start_cost       $ per start. Default 0
    min_on, min_off  hours. Default 1
    plant            units of one plant of which at most one is on. Default: each unit is its own plant
    available        False: out, cannot be on. Default True
    fixed            True: kept as given, on or off as `on` says and at `output`. Default False
    on, output       what the unit did (needed where fixed; `on` in the first hour is where the day starts from)
    on_before        on going into the first hour, where that differs from `on` there
    hours_on_before, hours_off_before   hours the plant has been on, or off, going into the first hour. A plant still
                     inside min_on or min_off is held for the hours that remain. Default: free to switch at once
    must_run         True: on whenever available. Default False
    cap_<product>    MW of the product it can carry while on. Default 0
    offline_<product>  MW of the product it can carry while off. Default 0

`system`, one row per hour:

    hour
    demand           MW to be met by the units, wind, solar and batteries in the tables
    renewable        MW wind and solar can give. Default 0
    net_peak         the highest demand less wind and solar inside the hour. Default: demand - renewable
    battery_power, battery_charge   MW the battery fleet can discharge and charge. Default 0
    battery_room     MWh between its lowest and highest state of charge. Default 0
    battery_energy   MWh held at the start of the hour (only the first hour is read). Default 0
    flexible_mw, flexible_bid       load that buys only below its bid. Default 0
    need_<product>   MW of the product required

Two more tables are optional. Without them the schedule has no network and a battery fleet that costs battery_cost.

`storage`, the battery fleet's offers, one row per hour and step:

    hour, mw, price  mw above 0: MW it sells (discharges) at this $/MWh or more. Below 0: MW it buys (charges) at
                     this $/MWh or less. An hour's steps add up; battery_power and battery_charge still cap them

`network`, a pair of tables (limits, factors):

    limits           hour, constraint, room (MW the flow may still rise: limit - flow), price ($/MW over the limit.
                     Default: shortage_price)
    factors          hour, constraint, unit, factor (the unit's shift factor on the constraint), output (the MW the
                     unit was at when the flow was measured. Default 0). The unit named opensced.core.commit.BATTERIES
                     is the battery fleet, and its output is discharge less charge
"""
import dataclasses
import re
import time

import numpy as np
import pandas as pd
import scipy.sparse as sp
from scipy.optimize import Bounds, LinearConstraint, milp


BATTERIES = '(batteries)'                                                 # the battery fleet's name in the network's factors table


@dataclasses.dataclass
class Schedule:
    """What `commit` decided.

    on            DataFrame unit x hour, True where the unit is on
    decided       DataFrame unit x hour, True where the schedule chose (False: out, or fixed and kept as given)
    output        DataFrame unit x hour, the MW planned (a plan: clearing the intervals sets the real dispatch)
    hours         DataFrame by hour: shortage, surplus, reserve_short, peak_short, curtailed, battery_charge,
                  battery_discharge, battery_energy, flexible_served, capacity_on (MW of decided units that are on),
                  over_limit (MW over line limits, summed over the hour's limits)
    units         the units table it was solved from (apply_schedule reads limits and prices from it)
    cost, gap, seconds, message"""
    on: pd.DataFrame
    decided: pd.DataFrame
    output: pd.DataFrame
    hours: pd.DataFrame
    units: pd.DataFrame
    cost: float
    gap: float
    seconds: float
    message: str

    def __repr__(self):
        h = self.hours
        return (f'Schedule: {len(self.on):,} units over {self.on.shape[1]} hours, {int(self.decided.any(axis=1).sum()):,} decided\n'
                f'  capacity on        {h.capacity_on.min() / 1e3:,.1f} to {h.capacity_on.max() / 1e3:,.1f} GW\n'
                f'  shortage           {h.shortage.sum():,.0f} MWh; reserves short {h.reserve_short.sum():,.0f} MWh\n'
                f'  cost               ${self.cost:,.0f} (gap {self.gap:.2%}, solved in {self.seconds:.0f} s)')


def _grid(units, col, names, H, default=np.nan):
    if col not in units:
        return np.full((len(names), H), default, float)
    g = units.pivot(index='unit', columns='hour', values=col).reindex(index=names, columns=range(H))
    return g.astype(float).to_numpy()


def _fill(a, default):
    """a unit x hour grid with gaps: the nearest hour that has a value, else the default"""
    a = pd.DataFrame(a).ffill(axis=1).bfill(axis=1).to_numpy(float)
    return np.where(np.isfinite(a), a, default)


def commit(units, system, look=24, gap=0.005, time_limit=600.0, within_hour=True, shortage_price=5000.0, surplus_price=500.0,
           reserve_price=1000.0, battery_efficiency=0.85, battery_cost=1.0, battery_reserve_hours=1.0, relax=False, storage=None,
           network=None):
    """The least-cost on/off schedule. See the module notes for the two tables and what the schedule holds.

        look                    hours after the day that are planned too (the day's first hours again)
        gap, time_limit         the solver stops within this share of the best possible cost, or after this many seconds
        within_hour             require the hour's highest net demand to be coverable (system.net_peak)
        shortage_price          $/MWh of demand not met; a quarter of it per MW not coverable inside an hour
        surplus_price           $/MWh of output nobody takes
        reserve_price           $/MWh of a reserve product not covered
        battery_efficiency      share of the energy charged that is stored
        battery_cost            $/MWh discharged (wear; it also stops charging and discharging at once)
        battery_reserve_hours   hours of energy a battery needs behind each MW of reserve
        relax                   on/off may be a fraction: a quick lower bound on the cost, not a schedule
        storage                 the battery fleet's offers by hour (see the module notes). battery_cost is then not used
        network                 (limits, factors): the line limits of each hour and the shift factors on them
    -> Schedule"""
    t0 = time.time()
    for name, table, need in (('units', units, ('unit', 'hour', 'low', 'high')), ('system', system, ('hour', 'demand'))):
        miss = [c for c in need if c not in table]
        if miss:
            raise ValueError(f'{name}: no column {miss}. See help(opensced.commit) for the table')
    steps = sorted((c for c in units if re.fullmatch(r'price_\d+', c)), key=lambda c: int(c.split('_')[1]))
    if not steps:
        raise ValueError('units: no price_1, price_2, ... columns (the $/MWh on equal steps of output between low and high)')
    if units.duplicated(['unit', 'hour']).any():
        raise ValueError('units: more than one row for a unit and hour')
    sy = system.set_index('hour').sort_index()
    H = len(sy)
    if list(sy.index) != list(range(H)):
        raise ValueError(f'system: hours must be 0 to {H - 1} with none missing; got {list(sy.index)[:5]}...')
    names = sorted(units['unit'].astype(str).unique())
    units = units.assign(unit=units['unit'].astype(str))
    N, NSEG = len(names), len(steps)
    look = int(min(max(look, 0), H))
    T = H + look
    hrs = [t % H for t in range(T)]
    prods = [c[5:] for c in sy.columns if c.startswith('need_')]
    K = len(prods)

    present = np.isfinite(_grid(units, 'high', names, H))
    flag = lambda col, default: np.nan_to_num(_grid(units, col, names, H, default), nan=default) >= 0.5
    gone = ~flag('available', 1.0) | ~present
    fixed = flag('fixed', 0.0) & ~gone
    was_on = flag('on', 0.0)
    must = flag('must_run', 0.0).any(axis=1)
    hsl, lsl = _fill(_grid(units, 'high', names, H), 0.0), _fill(_grid(units, 'low', names, H), 0.0)
    hsl = np.maximum(hsl, lsl)
    c = np.stack([_fill(_grid(units, s, names, H), np.nan) for s in steps], axis=2)
    c = np.where(np.isfinite(c), c, np.nanmedian(c) if np.isfinite(c).any() else 0.0)
    mc = _fill(_grid(units, 'min_cost', names, H), np.nan)
    mc = np.where(np.isfinite(mc), mc, c[:, :, 0])
    su = _fill(_grid(units, 'start_cost', names, H), 0.0)
    out_given = np.nan_to_num(_grid(units, 'output', names, H))
    first = lambda col, default: units.groupby('unit')[col].first().reindex(names).fillna(default) if col in units else pd.Series(default, index=names)
    mon, moff = first('min_on', 1).astype(int).clip(lower=1).to_numpy(), first('min_off', 1).astype(int).clip(lower=1).to_numpy()
    h_on, h_off = first('hours_on_before', np.nan).to_numpy(float), first('hours_off_before', np.nan).to_numpy(float)
    on0 = first('on_before', np.nan).to_numpy(float)
    on0 = np.where(np.isfinite(on0), on0 >= 0.5, was_on[:, 0])
    plant = units.groupby('unit')['plant'].first().reindex(names).astype(object) if 'plant' in units else pd.Series(None, index=names, dtype=object)
    gi = pd.factorize(plant.where(plant.notna(), pd.Series(names, index=names, dtype=object)).astype(str).to_numpy())[0]
    G = int(gi.max()) + 1 if N else 0
    room = np.maximum(hsl - lsl, 0.0)
    cap = {p: np.minimum(np.nan_to_num(_fill(_grid(units, f'cap_{p}', names, H), 0.0)), room) for p in prods}
    offl = {p: np.nan_to_num(_grid(units, f'offline_{p}', names, H)) for p in prods}
    col = lambda name, default=0.0: sy[name].astype(float).fillna(default).to_numpy() if name in sy else np.full(H, default)
    dem, re_ = col('demand'), col('renewable')
    net_peak = sy['net_peak'].astype(float).to_numpy() if 'net_peak' in sy else dem - re_
    b_dis, b_chg, b_room, b_e0 = col('battery_power'), col('battery_charge'), col('battery_room'), float(col('battery_energy')[0])
    fl_mw, fl_bid = col('flexible_mw'), col('flexible_bid')
    need_r = {p: col(f'need_{p}') for p in prods}
    kept = (out_given * fixed).sum(0)                                     # output of the units kept as given
    sell, buy = [[] for _ in range(H)], [[] for _ in range(H)]            # per hour: (MW, $/MWh) steps of the battery fleet
    if storage is not None:
        miss = [c_ for c_ in ('hour', 'mw', 'price') if c_ not in storage]
        if miss:
            raise ValueError(f'storage: no column {miss}. See help(opensced.commit) for the table')
        for h_, mw_, pr_ in zip(storage['hour'], pd.to_numeric(storage['mw']), pd.to_numeric(storage['price'])):
            if 0 <= int(h_) < H and np.isfinite(mw_) and np.isfinite(pr_) and abs(mw_) > 1e-9:
                (sell if mw_ > 0 else buy)[int(h_)].append((abs(float(mw_)), float(pr_)))
    lines = [[] for _ in range(H)]                                        # per hour: (room, price, [(unit index or -1 for the fleet, factor)], flow shift)
    if network is not None:
        limits, factors = network
        for name_, tab_, need_ in (('network limits', limits, ('hour', 'constraint', 'room')), ('network factors', factors, ('hour', 'constraint', 'unit', 'factor'))):
            miss = [c_ for c_ in need_ if c_ not in tab_]
            if miss:
                raise ValueError(f'{name_}: no column {miss}. See help(opensced.commit) for the table')
        where = {n: i for i, n in enumerate(names)}
        fac = {k_: g_ for k_, g_ in factors.assign(unit=factors['unit'].astype(str)).groupby(['hour', 'constraint'], sort=False)}
        lim_price = pd.to_numeric(limits['price']).fillna(shortage_price) if 'price' in limits else pd.Series(shortage_price, index=limits.index)
        for h_, c_, room_, pr_ in zip(limits['hour'], limits['constraint'], pd.to_numeric(limits['room']), lim_price):
            g_ = fac.get((h_, c_))
            if g_ is None or not 0 <= int(h_) < H or not np.isfinite(room_):
                continue
            at = pd.to_numeric(g_['output']).fillna(0.0).to_numpy(float) if 'output' in g_ else np.zeros(len(g_))
            terms, shift = [], 0.0
            for u_, f_, o_ in zip(g_['unit'], pd.to_numeric(g_['factor']).to_numpy(float), at):
                i_ = -1 if u_ == BATTERIES else where.get(u_)
                if i_ is None or not np.isfinite(f_) or abs(f_) < 1e-6 or (i_ >= 0 and fixed[i_, int(h_)]):
                    continue                                              # not in the schedule, or kept as given: it does nothing differently
                shift += f_ * o_
                if i_ < 0 or not gone[i_, int(h_)]:
                    terms.append((i_, f_))
            if terms:
                lines[int(h_)].append((float(room_), float(pr_), terms, shift))

    # variables, in order: on (unit, hour); start and stop (plant, hour); MW on each step; then by hour: shortage, surplus,
    # each product's shortfall; reserve by unit and product; battery charge, discharge, energy, curtailment, battery
    # reserves; reserve from units that are off; flexible load served; battery power at the peak, and what is uncovered there
    nu = N * T
    U = lambda i, t: i * T + t
    V = lambda g, t: nu + g * T + t
    W = lambda g, t: nu + G * T + g * T + t
    p0 = nu + 2 * G * T
    Pv = lambda i, t, s: p0 + (i * T + t) * NSEG + s
    s0 = p0 + nu * NSEG
    SH, SU = (lambda t: s0 + t), (lambda t: s0 + T + t)
    r0 = s0 + 2 * T
    RK = lambda t, k: r0 + t * K + k
    q0 = r0 + T * K
    RV = lambda i, t, k: q0 + (i * T + t) * K + k
    x0 = q0 + nu * K
    BC, BD, BE, CU = (lambda t: x0 + t), (lambda t: x0 + T + t), (lambda t: x0 + 2 * T + t), (lambda t: x0 + 3 * T + t)
    BR = lambda t, k: x0 + 4 * T + t * K + k
    n0 = x0 + 4 * T + T * K
    RN = lambda i, t, k: n0 + (i * T + t) * K + k
    f0 = n0 + nu * K
    FL, PB, PS = (lambda t: f0 + t), (lambda t: f0 + T + t), (lambda t: f0 + 2 * T + t)
    k0 = f0 + 3 * T                                                       # then the battery fleet's offer steps and the MW over each line limit
    n_sell, n_buy, n_line = [len(sell[h]) for h in hrs], [len(buy[h]) for h in hrs], [len(lines[h]) for h in hrs]
    o_sell = k0 + np.concatenate([[0], np.cumsum(n_sell)]).astype(int)
    o_buy = int(o_sell[-1]) + np.concatenate([[0], np.cumsum(n_buy)]).astype(int)
    o_line = int(o_buy[-1]) + np.concatenate([[0], np.cumsum(n_line)]).astype(int)
    nv = int(o_line[-1])
    cost, lb, ub, integ = np.zeros(nv), np.zeros(nv), np.ones(nv), np.zeros(nv)
    ub[p0:] = np.inf
    ub[n0:f0] = 0.0                                                       # opened below for units that can give a product while off
    integ[:nu] = 0 if relax else 1
    rows, cols, vals, lo, hi = [], [], [], [], []
    nr = 0

    def add(cs, vs, l, h):
        nonlocal nr
        rows.extend([nr] * len(cs)); cols.extend(cs); vals.extend(vs); lo.append(l); hi.append(h)
        nr += 1

    members = [np.flatnonzero(gi == g) for g in range(G)]
    for i in range(N):
        for t in range(T):
            h = hrs[t]
            w = (hsl[i, h] - lsl[i, h]) / NSEG
            cost[U(i, t)] = 0.0 if fixed[i, h] else mc[i, h] * lsl[i, h]
            if gone[i, h]:
                ub[U(i, t)] = 0
            elif fixed[i, h]:
                lb[U(i, t)] = ub[U(i, t)] = float(was_on[i, h])
            for s in range(NSEG):
                cost[Pv(i, t, s)] = c[i, h, s]
                ub[Pv(i, t, s)] = 0.0 if (fixed[i, h] or gone[i, h]) else max(w, 0.0)
                if w > 0:
                    add([Pv(i, t, s), U(i, t)], [1.0, -w], -np.inf, 0.0)
            for k in range(K):
                if fixed[i, h] or gone[i, h]:
                    ub[RV(i, t, k)] = 0.0
    for g in range(G):
        m = members[g]
        g0 = float(on0[m].any())
        mo, mf = int(mon[m].max()), int(moff[m].max())
        any_fixed = bool(fixed[m].any())
        if any_fixed or must[m].any():
            mo = mf = 1                                                   # kept as given somewhere, or always on: no minimum times
        out_ = [bool(gone[m, hrs[t]].all()) for t in range(T)]             # hours the whole plant is out by the day's data
        if g0 and np.isfinite(h_on[m]).any():                             # still inside its minimum time on going into the first hour
            for t in range(min(mo - int(np.nanmax(h_on[m])), T)):
                if not out_[t]:
                    add([U(i, t) for i in m], [1.0] * len(m), 1.0, np.inf)
        if not g0 and np.isfinite(h_off[m]).any():                        # still inside its minimum time off
            for t in range(min(mf - int(np.nanmin(h_off[m])), T)):
                for i in m:
                    ub[U(i, t)] = 0
        for t in range(T):
            h = hrs[t]
            cost[V(g, t)] = float(np.median(su[m, h]))
            if any_fixed:                                                 # kept as on the day: any change of configuration is allowed and free
                ub[V(g, t)] = ub[W(g, t)] = float(len(m))
                cost[V(g, t)] = 0.0
            fx = [i for i in m if fixed[i, h]]
            av = [i for i in m if not gone[i, h] and not fixed[i, h]]
            if len(m) > 1 and not fx:
                add([U(i, t) for i in m], [1.0] * len(m), -np.inf, 1.0)
            if fx:
                for i in av:
                    ub[U(i, t)] = 0.0                                     # another configuration of the plant is kept as given this hour
            elif must[m].any() and av:
                add([U(i, t) for i in av], [1.0] * len(av), 1.0, np.inf)
            cs, vs = [U(i, t) for i in m] + [V(g, t), W(g, t)], [1.0] * len(m) + [-1.0, 1.0]
            if t == 0:
                add(cs, vs, g0, g0)
            else:
                add(cs + [U(i, t - 1) for i in m], vs + [-1.0] * len(m), 0.0, 0.0)
            if mo > 1 and not out_[t]:                                    # an hour the day's data takes the plant out breaks no minimum time on
                a = max(0, t - mo + 1)
                add([V(g, k) for k in range(a, t + 1)] + [U(i, t) for i in m], [1.0] * (t - a + 1) + [-1.0] * len(m), -np.inf, 0.0)
            if mf > 1:
                a = max(0, t - mf + 1)
                ks = [k for k in range(a, t + 1) if not out_[k]]           # a stop the day's data forces starts no minimum time off
                if ks:
                    add([W(g, k) for k in ks] + [U(i, t) for i in m], [1.0] * len(ks) + [1.0] * len(m), -np.inf, 1.0)
    for t in range(T):
        h = hrs[t]
        cost[SH(t)], cost[SU(t)] = shortage_price, surplus_price
        act = [i for i in range(N) if not fixed[i, h] and not gone[i, h]]
        need = float(dem[h]) - float(kept[h])
        ub[FL(t)] = float(fl_mw[h]); cost[FL(t)] = -float(fl_bid[h])
        add([U(i, t) for i in act] + [Pv(i, t, s) for i in act for s in range(NSEG)] + [SH(t), SU(t), BD(t), BC(t), CU(t), FL(t)],
            [lsl[i, h] for i in act] + [1.0] * (len(act) * NSEG) + [1.0, -1.0, 1.0, -1.0, -1.0, -1.0], need - float(re_[h]), need - float(re_[h]))
        ub[BD(t)], ub[BC(t)], ub[BE(t)], ub[CU(t)] = float(b_dis[h]), float(b_chg[h]), float(b_room[h]), max(float(re_[h]), 0.0)
        cost[BD(t)] = battery_cost
        if storage is not None:                                           # the fleet sells and buys on its own offers
            cost[BD(t)] = 0.0
            for name_, steps_, o_, sign in (('sell', sell[h], o_sell[t], 1.0), ('buy', buy[h], o_buy[t], -1.0)):
                for j, (mw_, pr_) in enumerate(steps_):
                    ub[o_ + j], cost[o_ + j] = mw_, sign * pr_
                add([BD(t) if sign > 0 else BC(t)] + [o_ + j for j in range(len(steps_))], [1.0] + [-1.0] * len(steps_), 0.0, 0.0)
        for j, (room_, pr_, terms, shift) in enumerate(lines[h]):         # flow + sum(factor x (MW - output)) <= limit + over
            v = o_line[t] + j
            cost[v] = pr_
            cs, vs = [v], [-1.0]
            for i_, f_ in terms:
                if i_ < 0:
                    cs += [BD(t), BC(t)]; vs += [f_, -f_]
                else:
                    cs += [U(i_, t)] + [Pv(i_, t, s) for s in range(NSEG)]; vs += [f_ * lsl[i_, h]] + [f_] * NSEG
            add(cs, vs, -np.inf, room_ + shift)
        if t == 0:
            add([BE(t), BC(t), BD(t)], [1.0, -battery_efficiency, 1.0], b_e0, b_e0)
        else:
            add([BE(t), BE(t - 1), BC(t), BD(t)], [1.0, -1.0, -battery_efficiency, 1.0], 0.0, 0.0)
        add([BD(t)] + [BR(t, k) for k in range(K)], [1.0] * (K + 1), -np.inf, float(b_dis[h]))           # discharge and reserves share battery power
        if K:
            add([BR(t, k) for k in range(K)] + [BE(t)], [battery_reserve_hours] * K + [-1.0], -np.inf, 0.0)   # battery reserves need energy behind them
        ub[PB(t)] = ub[PS(t)] = 0.0
        if within_hour:
            ub[PB(t)], ub[PS(t)], cost[PS(t)] = float(b_dis[h]), np.inf, shortage_price * 0.25
            add([U(i, t) for i in act] + [PB(t), PS(t)], [hsl[i, h] for i in act] + [1.0, 1.0], float(net_peak[h]) - float(kept[h]), np.inf)
            add([PB(t), BE(t)], [0.5, -1.0], -np.inf, 0.0)
            if t == 0:
                ub[PB(t)] = min(ub[PB(t)], 2.0 * b_e0)
            else:
                add([PB(t), BE(t - 1)], [0.5, -1.0], -np.inf, 0.0)
        for k, p in enumerate(prods):
            ub[BR(t, k)] = float(b_dis[h]); cost[RK(t, k)] = reserve_price
            off = [i for i in act if offl[p][i, h] > 0]
            add([RV(i, t, k) for i in act] + [RK(t, k), BR(t, k)] + [RN(i, t, k) for i in off], [1.0] * (len(act) + 2 + len(off)), float(need_r[p][h]), np.inf)
            for i in off:                                                 # from a unit that is off, only while it is off
                ub[RN(i, t, k)] = float(offl[p][i, h])
                add([RN(i, t, k), U(i, t)], [1.0, float(offl[p][i, h])], -np.inf, float(offl[p][i, h]))
            for i in act:
                add([RV(i, t, k), U(i, t)], [1.0, -cap[p][i, h]], -np.inf, 0.0)
        if K:
            for i in act:                                                 # energy and reserves share the unit
                add([RV(i, t, k) for k in range(K)] + [Pv(i, t, s) for s in range(NSEG)] + [U(i, t)], [1.0] * (K + NSEG) + [-(hsl[i, h] - lsl[i, h])], -np.inf, 0.0)
    A = sp.csr_matrix((vals, (rows, cols)), shape=(nr, nv))
    r = milp(cost, constraints=LinearConstraint(A, np.array(lo), np.array(hi)), bounds=Bounds(lb, ub), integrality=integ,
             options=dict(mip_rel_gap=gap, time_limit=time_limit, disp=False))
    if r.x is None:
        raise RuntimeError(f'the commitment schedule did not solve: {r.message}')
    x = r.x
    u = x[:nu].reshape(N, T)[:, :H] > 0.5
    mw = x[p0:s0].reshape(N, T, NSEG).sum(2)[:, :H]
    planned = np.where(fixed, out_given, u * lsl + mw)
    decided = ~gone & ~fixed
    frame = lambda a: pd.DataFrame(a, index=pd.Index(names, name='unit'), columns=pd.RangeIndex(H, name='hour'))
    hours = pd.DataFrame({'shortage': x[s0:s0 + T][:H], 'surplus': x[s0 + T:r0][:H], 'reserve_short': x[r0:q0].reshape(T, K).sum(1)[:H] if K else np.zeros(H),
                          'peak_short': x[f0 + 2 * T:k0][:H], 'curtailed': x[x0 + 3 * T:x0 + 4 * T][:H], 'battery_charge': x[x0:x0 + T][:H],
                          'battery_discharge': x[x0 + T:x0 + 2 * T][:H], 'battery_energy': x[x0 + 2 * T:x0 + 3 * T][:H], 'flexible_served': x[f0:f0 + T][:H],
                          'capacity_on': (u * hsl * decided).sum(0),
                          'over_limit': [float(x[o_line[t]:o_line[t + 1]].sum()) for t in range(H)]}, index=pd.RangeIndex(H, name='hour'))
    keep = ['unit', 'hour', 'low', 'high'] + steps
    return Schedule(on=frame(u), decided=frame(decided), output=frame(planned), hours=hours, units=units[keep].copy(), cost=float(r.fun),
                    gap=float(getattr(r, 'mip_gap', np.nan)), seconds=time.time() - t0, message=str(r.message))


def apply_schedule(inputs, schedule, is_on=None, is_off=None, on_status=None):
    """`inputs` for one interval with the schedule's on/off in place of its own. The hour is the clock hour of inputs.time.

    A unit the schedule has on that is off in the tables becomes dispatchable between its `low` and `high` from the
    schedule's units table, starting from 0 MW and free to reach any of it, on the offer steps the schedule used.
    A unit the schedule has off that is on in the tables is held at 0 MW. Units the schedule did not decide, and
    units where the schedule and the tables agree, are left as they are.

        is_on, is_off   functions resources table -> a True/False array saying which rows are on, and which are off
                        and could be started. Defaults: on = dispatchable; off = not dispatchable and at 0 MW
        on_status       the status code to give a unit that is switched on, if the table has a `status` column
    -> a new Inputs; inputs.notes['schedule'] counts what was switched"""
    if inputs.time is None:
        raise ValueError('apply_schedule: inputs.time is not set, so the hour of the schedule is not known')
    h = pd.Timestamp(inputs.time).hour
    if h not in schedule.on.columns:
        raise ValueError(f'apply_schedule: the schedule has no hour {h}')
    r = inputs.resources.copy().reset_index(drop=True)
    disp = r['dispatchable'].fillna(False).to_numpy(bool) if 'dispatchable' in r else np.ones(len(r), bool)
    out = pd.to_numeric(r['output'], errors='coerce').fillna(0.0).to_numpy(float) if 'output' in r else np.zeros(len(r))
    on_now = np.asarray(is_on(r), bool) if is_on is not None else disp
    off_now = np.asarray(is_off(r), bool) if is_off is not None else ~disp & (np.abs(out) < 1e-6)
    name = r['name'].astype(str)
    want = name.map(schedule.on[h]).to_numpy(object)
    dec = name.map(schedule.decided[h]).fillna(False).to_numpy(bool)
    turn_on = dec & off_now & (want == True)                             # noqa: E712  (an object column: True, False or missing)
    turn_off = dec & on_now & disp & (want == False)                     # noqa: E712
    eo = inputs.energy_offers
    tab = schedule.units[schedule.units['hour'] == h].set_index('unit')
    steps = [c for c in tab.columns if c.startswith('price_')]
    n, add, started = len(steps), [], []
    for k in np.flatnonzero(turn_on):
        u = name.iloc[k]
        lo, hi = float(tab.at[u, 'low']), float(tab.at[u, 'high'])
        if not hi > 0.5:
            continue
        started.append(k)
        w = (hi - lo) / n
        pr = np.maximum.accumulate(tab.loc[u, steps].to_numpy(float))
        add += [(u, lo + w * (s + 0.5 if 0 < s < n - 1 else (0 if s == 0 else n)), float(pr[s])) for s in range(n)]
        for col_, v in (('low', lo), ('high', hi), ('ramp_low', lo), ('ramp_high', hi), ('output', 0.0), ('telemetered', 0.0)):
            if col_ in r or col_ in ('low', 'high', 'output'):
                r.loc[k, col_] = v
    if started:
        r.loc[started, 'dispatchable'] = True
        if 'status' in r and on_status is not None:
            r.loc[started, 'status'] = on_status
        if 'mitigated' in r:
            r.loc[started, 'mitigated'] = False
    stopped = list(np.flatnonzero(turn_off))
    off_names = name.iloc[stopped].tolist()
    for col_ in ('low', 'high', 'ramp_low', 'ramp_high'):
        if col_ in r and stopped:
            r.loc[stopped, col_] = 0.0
    if add or off_names:
        new = pd.DataFrame(add + [(u, 0.0, 0.0) for u in off_names for _ in range(2)], columns=['resource', 'mw', 'price'])
        base = eo if eo is not None else pd.DataFrame(columns=['resource', 'mw', 'price'])
        for c_ in base.columns:
            if c_ not in new:
                new[c_] = np.nan
        eo = pd.concat([base[~base['resource'].isin(set(new['resource']))], new[list(base.columns)]], ignore_index=True)
    note = dict(turned_on=len(started), turned_off=len(stopped), on_mw=float(pd.to_numeric(r['high']).iloc[started].sum()) if started else 0.0,
                off_mw=float(out[stopped].sum()) if stopped else 0.0)
    return inputs.copy(resources=r, energy_offers=eo, notes=dict(inputs.notes or {}, schedule=note))
