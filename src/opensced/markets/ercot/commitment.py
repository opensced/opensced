"""ERCOT: one day of the 60-Day SCED Disclosure -> the two tables of opensced.commit.

Everything comes from the day's own files. Per thermal unit and clock hour:

    low, high       the hour's median LSL and HSL. An hour with no HSL takes the unit's median HSL while on that day; a
                    missing or impossible LSL takes the unit's usual share of HSL that day, else its technology's
    price_1..4      the SCED1 curve (the offer before mitigation; the three-part offer curve if there is none) at the
                    middle of four equal steps between LSL and HSL, never falling from one step to the next
    min_cost        the minimum-energy offer
    start_cost      the hot start-up offer for a unit on at the start of the day, the intermediate one otherwise; a
                    unit with none takes its technology's median $ per MW that day
    available       not on outage (OUT, NA, EMR, EMRSWGR) for most of the hour
    fixed           kept as on the day: on an Output Schedule (ONOS) for most of the hour, nuclear, or with no HSL
    cap_<product>   Reg-Up 5 minutes of ramp, ECRS 10, Non-Spin 30, RRS 20% of HSL, each inside HSL - LSL
    offline_NonSpin HSL in an hour the unit telemetered OFFQS (a quick-start unit gives Non-Spin while off)
    plant           a combined cycle's configurations (..._CC1_1, ..._CC1_2) are one plant

ERCOT does not publish minimum times on and off. MIN_HOURS has an assumed number of hours for each technology, used
for both; pass `min_hours` (unit -> hours) to replace it for the units you know. `must_run` names units that are on
whenever they are available (a plant that also supplies steam, say).

Per hour for the system: demand is the hour's highest total output less hydro and anything else that is not thermal,
wind, solar or storage (kept as on the day); wind and solar are their HSL; the battery fleet is the sum of the
storage resources that are on; each reserve product's need is what thermal units and batteries carried.

Two optional tables come from the run in the middle of each clock hour. `storage(day)` adds up the battery fleet's
energy offers into steps of price. `network(day, shift_factors, resource_nodes)` is that run's line limits with the
room left on each, and the shift factors of the thermal units and of the battery fleet (weighted by each battery's
power range). Wind and solar are left where they were on the day.
"""
import re

import numpy as np
import pandas as pd

from opensced.markets.ercot.adapter import RES, STORAGE_TYPES, TS

THERMAL = ('CCGT90', 'CCLE90', 'SCGT90', 'SCLE90', 'GSREH', 'GSNONR', 'GSSUP', 'CLLIG', 'NUC', 'DSL', 'RENEW')
RENEWABLE = ('WIND', 'PVGR')
ON = ('ON', 'ONREG', 'ONOS', 'ONRUC', 'ONHOLD', 'ONOPTOUT', 'ONTEST', 'ONEMR', 'ONSC', 'STARTUP', 'SHUTDOWN')
OUT = ('OUT', 'NA', 'EMR', 'EMRSWGR')
MOVABLE_ON = ('ON', 'ONL', 'ONREG', 'ONRUC', 'ONHOLD', 'ONOPTOUT')       # statuses apply() may switch off
MIN_HOURS = {'CLLIG': 24, 'GSREH': 8, 'GSSUP': 8, 'GSNONR': 8, 'RENEW': 8, 'CCGT90': 4, 'CCLE90': 4, 'SCGT90': 1, 'SCLE90': 1, 'DSL': 1}
PRODUCTS = {'RegUp': ('ASAwardsREGUP',), 'RRS': ('ASAwardsRRSPFR', 'ASAwardsRRSUFR', 'ASAwardsRRSFFR'), 'ECRS': ('ASAwardsECRS',), 'NonSpin': ('ASAwardsNSPIN',)}
RAMP_MINUTES = {'RegUp': 5.0, 'ECRS': 10.0, 'NonSpin': 30.0}
STEPS = 4
PRICE_EDGES = (-100.0, 0.0, 10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 80.0, 100.0, 150.0, 250.0, 500.0, 1000.0)   # $/MWh between the fleet's offer steps


def _curve(row, lo, hi):
    for pre, n in (('SCED1Curve', 35), ('submittedTPO', 10)):
        mw = np.array([row.get(f'{pre}MW{i}', np.nan) for i in range(1, n + 1)], float)
        pr = np.array([row.get(f'{pre}Price{i}', np.nan) for i in range(1, n + 1)], float)
        k = np.isfinite(mw) & np.isfinite(pr) & (pr > -200)
        if k.sum() >= 1:
            mw, pr = mw[k], pr[k]
            o = np.argsort(mw, kind='stable')
            mid = lo + (np.arange(STEPS) + 0.5) / STEPS * max(hi - lo, 0.0)
            return np.maximum.accumulate(np.interp(mid, mw[o], pr[o]))
    return np.full(STEPS, np.nan)


def plant_of(unit):
    m = re.match(r'(.+_CC\d+)_\d+$', unit)
    return m.group(1) if m else unit


def tables(day, min_hours=None, must_run=()):
    """-> (units, system) for opensced.commit, from a Day read by read_day().

        min_hours   unit -> minimum hours on and off, for the units where you know it. The rest use MIN_HOURS
        must_run    units that are on whenever they are available"""
    s = day.sced
    num = lambda c: pd.to_numeric(s[c], errors='coerce') if c in s else pd.Series(np.nan, index=s.index)
    date = s[TS].dt.strftime('%Y-%m-%d').mode().iloc[0]
    s = s[s[TS].dt.strftime('%Y-%m-%d') == date]
    d = pd.DataFrame({'t': s[TS], 'unit': s[RES], 'type': s['Resource Type'].astype(str).str.strip(), 'st': s['Telemetered Resource Status'].astype(str).str.strip(),
                      'hsl': num('HSL'), 'lsl': num('LSL'), 'out': num('Telemetered Net Output'), 'ramp': num('rampRateUp'), 'su_hot': num('startUpHotOffer'),
                      'su_int': num('startUpInterOffer'), 'min_cost': num('minGenCost'), 'soc': num('SOC'), 'soc_min': num('minSOC'), 'soc_max': num('maxSOC')}, index=s.index)
    for p, cols in PRODUCTS.items():
        d['a_' + p] = sum(num(c).fillna(0.0) for c in cols)
    d['hour'] = d.t.dt.hour
    d['on'], d['gone'], d['sched'], d['qs'] = d.st.isin(ON), d.st.isin(OUT), d.st.eq('ONOS'), d.st.eq('OFFQS')

    # ---- thermal units, by hour
    th = d[d.type.isin(THERMAL)].sort_values(['unit', 't'])
    for p in PRODUCTS:
        th = th.assign(**{'r_' + p: th['a_' + p] * th.on})
    g = th.groupby(['unit', 'hour'])
    h = g.agg(type=('type', 'first'), on=('on', 'mean'), gone=('gone', 'mean'), sched=('sched', 'mean'), qs=('qs', 'max'), hsl=('hsl', 'median'), lsl=('lsl', 'median'),
              output=('out', 'mean'), ramp=('ramp', 'median'), su_hot=('su_hot', 'median'), su_int=('su_int', 'median'), min_cost=('min_cost', 'median'), on_first=('on', 'first')).reset_index()
    first = s.loc[g.head(1).index].assign(hour=lambda x: x[TS].dt.hour).set_index([RES, 'hour'])
    pr = np.array([_curve(first.loc[(u, hr)], lo, hi) for u, hr, lo, hi in zip(h.unit, h.hour, h.lsl, h.hsl)])
    on_rows = th[th.on]
    typ = h.groupby('unit').type.first()
    hsl_typ = on_rows.groupby('unit').hsl.median()
    ratio = (on_rows.lsl / on_rows.hsl.clip(lower=1)).groupby(on_rows.unit).median()
    ratio_type = ratio.groupby(typ.reindex(ratio.index)).median()
    su_mw = (h.su_hot / h.hsl.clip(lower=1)).groupby(h.unit).median()
    su_type = su_mw.groupby(typ.reindex(su_mw.index)).median()
    hsl = h.hsl.where(h.hsl.fillna(0) > 0.5, h.unit.map(hsl_typ)).fillna(0.0)
    r_ = h.unit.map(ratio).fillna(h.type.map(ratio_type)).fillna(0.4)
    lsl = h.lsl.where((h.lsl > 0) & (h.lsl <= hsl), r_ * hsl).fillna(0.0)
    hsl = np.maximum(hsl, lsl)
    fb = h.unit.map(su_mw).fillna(h.type.map(su_type)).fillna(su_mw.median() if su_mw.notna().any() else 0.0).fillna(0.0) * hsl
    hot = h.su_hot.where(h.su_hot > 0, fb)
    inter = h.su_int.where(h.su_int > 0, hot)
    on0 = h[h.hour == h.hour.min()].set_index('unit').on_first.astype(bool)
    started_on = h.unit.map(on0).fillna(False).astype(bool)
    room = np.maximum(hsl - lsl, 0.0)
    ramp = h.ramp.fillna(0.0)
    mh = h.type.map(MIN_HOURS).fillna(1)
    if min_hours is not None:
        mh = h.unit.map(pd.Series(min_hours, dtype=float)).fillna(mh)
    units = pd.DataFrame({'unit': h.unit, 'hour': h.hour, 'type': h.type, 'plant': h.unit.map(plant_of), 'low': lsl, 'high': hsl})
    for i in range(STEPS):
        units[f'price_{i + 1}'] = np.clip(pr[:, i], -250.0, 5000.0)
    units['min_cost'] = h.min_cost.where(h.min_cost > 0)
    units['start_cost'] = np.where(started_on, hot, inter)
    units['min_on'] = units['min_off'] = mh.astype(int).to_numpy()
    units['available'] = (h.gone < 0.5).to_numpy()
    units['fixed'] = ((h.sched >= 0.5) | h.type.eq('NUC') | (hsl <= 0.5)).to_numpy()
    units['on'] = (h.on >= 0.5).to_numpy()
    units['on_before'] = started_on.to_numpy()
    units['output'] = h.output.fillna(0.0).to_numpy()
    units['must_run'] = h.unit.isin(set(must_run)).to_numpy()
    for p in PRODUCTS:
        units['cap_' + p] = np.minimum(0.2 * hsl if p == 'RRS' else ramp * RAMP_MINUTES[p], room)
    units['offline_NonSpin'] = np.where(h.qs.astype(bool), hsl, 0.0)

    # ---- the system, by hour
    d = d.assign(hsl=d.hsl.fillna(0.0), lsl=d.lsl.fillna(0.0), out=d.out.fillna(0.0), soc=d.soc.fillna(0.0), soc_min=d.soc_min.fillna(0.0), soc_max=d.soc_max.fillna(0.0))
    is_th, is_re, is_b = d.type.isin(THERMAL), d.type.isin(RENEWABLE), d.type.isin(STORAGE_TYPES)
    x = pd.DataFrame({'t': d.t, 'hour': d.hour, 'dem': d.out, 'other': d.out * ~(is_th | is_re | is_b), 're': d.hsl * is_re * d.on,
                      'b_dis': d.hsl.clip(lower=0) * is_b * d.on, 'b_chg': (-d.lsl).clip(lower=0) * is_b * d.on,
                      'b_room': (d.soc_max - d.soc_min).clip(lower=0) * is_b * d.on, 'b_e': (d.soc - d.soc_min).clip(lower=0) * is_b * d.on})
    for p in PRODUCTS:
        x['q_' + p] = d['a_' + p] * (is_th | is_b)
    run = x.groupby(['hour', 't']).sum().reset_index()
    run['net'] = run.dem - run.re
    by = run.groupby('hour')
    m = by.mean(numeric_only=True)
    system = pd.DataFrame({'demand': by.dem.max() - m.other, 'renewable': m.re, 'net_peak': by.net.max() - m.other, 'battery_power': m.b_dis, 'battery_charge': m.b_chg,
                           'battery_room': m.b_room, 'battery_energy': run.sort_values('t').groupby('hour').b_e.first()})
    for p in PRODUCTS:
        system['need_' + p] = m['q_' + p]
    system = system.reindex(range(24)).ffill().bfill().rename_axis('hour').reset_index()
    return units, system


def apply(inputs, schedule):
    """opensced.apply_schedule with ERCOT's statuses: only a unit that is OFF is switched on, and only a unit in an
    on-line status SCED dispatches is switched off."""
    from opensced.core.commit import apply_schedule
    st = lambda r: r['status'].astype(str).str.strip()
    return apply_schedule(inputs, schedule, is_on=lambda r: st(r).isin(MOVABLE_ON).to_numpy(), is_off=lambda r: st(r).eq('OFF').to_numpy(), on_status='ON')


def _middle_runs(day):
    """clock hour -> the run in the middle of it"""
    t = pd.Series(pd.to_datetime(list(day.times)))
    date = t.dt.strftime('%Y-%m-%d').mode().iloc[0]
    t = t[t.dt.strftime('%Y-%m-%d') == date]
    return {int(h): g.iloc[len(g) // 2] for h, g in t.groupby(t.dt.hour)}


def _batteries(inputs):
    r = inputs.resources
    r = r.set_index(r['name'].astype(str))
    return r[r['type'].astype(str).str.strip().isin(STORAGE_TYPES) & r['dispatchable'].fillna(False).astype(bool)]


def storage(day, **options):
    """-> the `storage` table of opensced.commit: the battery fleet's energy offers by clock hour, as steps of price.
    Each battery's offer curve is cut at its own limits; what it offers above 0 MW is sold, below 0 MW bought."""
    edges = np.array((-np.inf,) + PRICE_EDGES + (np.inf,))
    rows = []
    for h, t in _middle_runs(day).items():
        x = day.inputs(t, **options)
        b, eo = _batteries(x), x.energy_offers
        if not len(b) or eo is None:
            continue
        seg = []
        for u, g in eo[eo['resource'].astype(str).isin(set(b.index))].sort_values(['resource', 'mw']).groupby('resource', sort=False):
            mw = np.clip(g['mw'].to_numpy(float), float(b.at[str(u), 'low']), float(b.at[str(u), 'high']))
            pr = g['price'].to_numpy(float)
            seg += [(a, c, (p + q) / 2) for a, c, p, q in zip(mw[:-1], mw[1:], pr[:-1], pr[1:]) if c > a]
        if not seg:
            continue
        a, c, p = (np.array(v, float) for v in zip(*seg))
        for sign, w in ((1.0, np.clip(c, 0, None) - np.clip(a, 0, None)), (-1.0, np.clip(c, None, 0) - np.clip(a, None, 0))):
            k = np.searchsorted(edges, p, side='right') - 1
            for j in np.unique(k[w > 1e-6]):
                m = (k == j) & (w > 1e-6)
                rows.append((h, sign * float(w[m].sum()), float((p[m] * w[m]).sum() / w[m].sum())))
    return pd.DataFrame(rows, columns=['hour', 'mw', 'price'])


def network(day, shift_factors, resource_nodes=None, cutoff=1e-4, **options):
    """-> the `network` pair of opensced.commit, (limits, factors), from the run in the middle of each clock hour."""
    from opensced.core.commit import BATTERIES
    from opensced.core.features.network import resource_shift_factors
    lim, fac = [], []
    for h, t in _middle_runs(day).items():
        x = day.inputs(t, shift_factors=shift_factors, resource_nodes=resource_nodes, **options)
        c = x.constraints
        if c is None or not len(c) or x.shift_factors is None:
            continue
        r = x.resources
        r = r.set_index(r['name'].astype(str))
        sf = x.shift_factors if x.resource_nodes is None else resource_shift_factors(x.shift_factors, x.resource_nodes)
        sf = sf.reindex(index=c['name'].to_numpy()).fillna(0.0)
        sf.columns = sf.columns.astype(str)
        th = [u for u in r.index[r['type'].astype(str).str.strip().isin(THERMAL)] if u in sf.columns]
        b = _batteries(x)
        b = b[b.index.isin(sf.columns)]
        w = (b['high'] - b['low']).clip(lower=0).to_numpy(float)
        fleet = (sf[list(b.index)].to_numpy(float) * w).sum(1) / max(w.sum(), 1.0) if len(b) else np.zeros(len(c))
        price = pd.to_numeric(c['max_shadow_price'], errors='coerce') if 'max_shadow_price' in c else pd.Series(np.nan, index=c.index)
        out = pd.to_numeric(r['output'], errors='coerce').fillna(0.0)
        for j, (name, room, pr) in enumerate(zip(c['name'], pd.to_numeric(c['limit']) - pd.to_numeric(c['flow']), price)):
            lim.append((h, name, float(room), float(pr)))
            f = sf.iloc[j][th]
            f = f[f.abs() >= cutoff]
            fac += [(h, name, u, float(v), float(out[u])) for u, v in f.items()]
            if abs(fleet[j]) >= cutoff:
                fac.append((h, name, BATTERIES, float(fleet[j]), float(out[b.index].sum())))
    return (pd.DataFrame(lim, columns=['hour', 'constraint', 'room', 'price']), pd.DataFrame(fac, columns=['hour', 'constraint', 'unit', 'factor', 'output']))
