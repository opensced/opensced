"""Clearing a run of intervals one after another, each starting from where the last one ended.

Most of an interval's inputs come from outside: demand, offers, limits, the constraints. A few do not. They are the
result of the interval before:

    output   where each dispatchable resource starts: its dispatch in the interval before
    ramp     how far it can move from there: [output - ramp_down x minutes, output + ramp_up x minutes], inside its
             sustained limits (needs the resources columns ramp_up and ramp_down, MW per minute)
    soc      a battery's state of charge: what it held, less what it discharged, plus what it charged

`carry` says which of these the sequence works out itself; the rest are read from each interval's tables as given.
A resource that is not dispatchable keeps the output it was given, because that is a schedule and not a result.
A carried output is held inside the new interval's sustained limits: a wind farm whose limit fell cannot start above it.

Carrying output assumes every resource did exactly what it was told. Real fleets drift from their instructions, so a
chained run departs from a market's own record even with perfect inputs; that gap is the cost of the assumption.

When a resource's starting output changes, each constraint's `flow` is moved with it, so the tables still describe
the same network: flow is the flow with every resource at its `output`.

`anchor` changes how a carried quantity is worked out when the tables given already describe a real day. Without it
the quantity is rebuilt from scratch at every step, and any error in the rule adds up over the run. With
anchor=('soc',) a battery's state of charge is the one in this interval's table, moved by what the sequence did
differently from the tables so far:

    soc = given soc + (soc carried into the interval before - soc given for it)
                    - (energy dispatched in the interval before - energy the tables say was dispatched in it)

A battery dispatched exactly as its table's `output` says keeps exactly its table's state of charge, so the real
efficiency and anything else the rule does not know stay in. Only a difference in dispatch is carried.

With anchor=('ramp',) the same is done for the range a resource can reach. The range in this interval's table was
built from where the resource really was, which is rarely exactly where it was told to be. It is kept, and moved by
how far the sequence's dispatch in the interval before was from the table's:

    ramp_low, ramp_high = given ramp_low, ramp_high + (dispatch in the interval before - its table's output)

held inside the interval's sustained limits. A resource dispatched as its table says keeps its table's range.
An end of the given range that sits on a sustained limit was cut off there, so it is not moved away from the limit:
a resource that is behind can still climb to its limit at its own ramp rate. Sustained limits are often reported
rounded while the range is not, so an end within rules.limit_rounding of a limit counts as cut, and the limit is then
taken to be that end: the range in the table is the finer of the two numbers.

Both need tables that hold a real outcome (a past day); a forecast has none and carries from scratch.

`sparse` is for a sequence that clears only some of a market's intervals: every third one, say, to study a long
period quickly. Each interval cleared then stands for all the time until the next. Without `sparse` two things are
still sized for one interval and are wrong for a longer step:

    ramp     the carried range is one interval of ramp wide. With `sparse` it is widened by
             (time since the interval before / rules.interval_hours), inside the sustained limits, so a unit
             coming back from zero climbs as fast as its ramp rate allows and not a third as fast
    storage  a battery needs energy for one interval behind its dispatch, but a whole step of energy is taken from
             its state of charge afterwards. With `sparse` the interval is cleared with rules.interval_hours set to
             the step, so a battery is only dispatched for what it can deliver over the whole step

Nothing changes when the intervals are one rulebook interval apart. `sparse=True` takes the step from the intervals'
times (the first interval, which has none before it, is cleared as the rulebook says). A number of hours sets the
step for every interval.
"""
import dataclasses

import numpy as np
import pandas as pd

from opensced.core.features.network import resource_shift_factors
from opensced.core.model import clear
from opensced.core.result import DayResult
from opensced.core.rules import Rules

CARRY = ('output', 'ramp', 'soc')
ANCHOR = ('ramp', 'soc')


def carry_forward(inputs, previous, rules, carry=CARRY, hours=None, anchor=(), sparse=False):
    """`inputs` for the next interval, updated with what `previous` (the Result of the interval before) left behind.

    hours: time between the two intervals. Default: rules.interval_hours.
    anchor: carried quantities to keep as a difference from the tables given instead of rebuilding them: 'ramp', 'soc'.
    sparse: the intervals are further apart than one rulebook interval and each stands for the whole step: the
            carried ramp range is widened to what the resource can reach in `hours`. See the module notes.
    -> a new Inputs; `inputs` is not changed."""
    bad = set(carry) - set(CARRY)
    if bad:
        raise ValueError(f'carry: unknown {sorted(bad)}. Choose from {CARRY}')
    bad = set(anchor) - set(ANCHOR)
    if bad:
        raise ValueError(f'anchor: unknown {sorted(bad)}. Choose from {ANCHOR}')
    if set(anchor) - set(carry):
        raise ValueError(f'anchor: {sorted(set(anchor) - set(carry))} is not carried. Add it to carry')
    if previous is None or not previous.solved or not carry:
        return inputs
    hours = rules.interval_hours if hours is None else hours
    res = inputs.resources.copy().reset_index(drop=True)
    last = previous.dispatch
    was = previous._inputs.resources.set_index('name')
    was_disp = was['dispatchable'] if 'dispatchable' in was else pd.Series(True, index=was.index)
    now_disp = res['dispatchable'].fillna(False).to_numpy(bool) if 'dispatchable' in res else np.ones(len(res), bool)
    moved = now_disp & res['name'].isin(last.index).to_numpy() & res['name'].map(was_disp).fillna(False).to_numpy(bool)
    old = pd.to_numeric(res['output'], errors='coerce').fillna(0.0).to_numpy(float) if 'output' in res else np.zeros(len(res))
    low_, high_ = pd.to_numeric(res['low'], errors='coerce').to_numpy(float), pd.to_numeric(res['high'], errors='coerce').to_numpy(float)
    ranged = 'ramp' in anchor and 'ramp_low' in res and 'ramp_high' in res
    if ranged:                                                             # the limits the given range was really cut at
        g_lo, g_hi = (pd.to_numeric(res[k], errors='coerce').to_numpy(float) for k in ('ramp_low', 'ramp_high'))
        cut_lo, cut_hi = g_lo <= low_ + rules.limit_rounding, g_hi >= high_ - rules.limit_rounding
        low_, high_ = np.where(cut_lo, g_lo, low_), np.where(cut_hi, g_hi, high_)
    new = np.where(moved, np.clip(res['name'].map(last).to_numpy(float), low_, np.maximum(high_, low_)), old)   # inside this interval's limits
    out = inputs.copy(resources=res, notes=dict(inputs.notes))
    told = previous._inputs.notes.get('given', {})                         # what the tables said, before anything was carried
    out0 = told['output'] if 'output' in told else pd.to_numeric(was['output'], errors='coerce') if 'output' in was else None
    if 'output' in carry or 'ramp' in carry:
        c = inputs.constraints
        if c is not None and len(c) and inputs.shift_factors is not None:          # keep flow = flow at the new outputs
            sf = inputs.shift_factors if inputs.resource_nodes is None else resource_shift_factors(inputs.shift_factors, inputs.resource_nodes)
            M = sf.reindex(index=c['name'].to_numpy(), columns=res['name'].to_numpy()).fillna(0.0).to_numpy(float)
            out.constraints = c.assign(flow=pd.to_numeric(c['flow']).to_numpy(float) + M @ (new - old))
        res['output'] = new
    if ranged and out0 is not None:                                        # the given range, moved with the dispatch
        shift = res['name'].map(last).to_numpy(float) - res['name'].map(out0).to_numpy(float)
        ok = moved & np.isfinite(shift) & np.isfinite(g_lo) & np.isfinite(g_hi)
        top = np.maximum(high_, low_)
        lo, hi = np.clip(g_lo + shift, low_, top), np.clip(g_hi + shift, low_, top)
        # An end that sits on a sustained limit was cut there: the table does not say how far past it the resource
        # could have gone, so sliding it would move the limit itself and a resource that fell behind could never
        # catch up. That end stays on the limit when the shift is towards it, and otherwise is what the resource
        # reaches from where the sequence left it (the limit again when it has no ramp rate).
        m, tol = rules.dispatch_minutes, rules.tolerance_mw
        up, down = (pd.to_numeric(res[k], errors='coerce').to_numpy(float) if k in res else np.full(len(res), np.nan) for k in ('ramp_up', 'ramp_down'))
        reach_hi = np.where(np.isfinite(up), np.minimum(new + up * m, top), top)
        reach_lo = np.where(np.isfinite(down), np.maximum(new - down * m, low_), low_)
        hi = np.where(cut_hi, np.where(shift >= -tol, top, reach_hi), hi)
        lo = np.where(cut_lo, np.where(shift <= tol, low_, reach_lo), lo)
        res['ramp_high'] = np.where(ok, np.maximum(hi, lo), g_hi)
        res['ramp_low'] = np.where(ok, lo, g_lo)
    elif 'ramp' in carry and 'ramp_up' in res and 'ramp_down' in res:
        up, down = (pd.to_numeric(res[k], errors='coerce').to_numpy(float) for k in ('ramp_up', 'ramp_down'))
        low, high = pd.to_numeric(res['low']).to_numpy(float), pd.to_numeric(res['high']).to_numpy(float)
        m = rules.dispatch_minutes
        ok = moved & np.isfinite(up) & np.isfinite(down)
        hi, lo = np.minimum(new + up * m, high), np.maximum(new - down * m, low)
        hi = np.maximum(hi, lo)
        res['ramp_high'] = np.where(ok, hi, pd.to_numeric(res['ramp_high'], errors='coerce') if 'ramp_high' in res else high)
        res['ramp_low'] = np.where(ok, lo, pd.to_numeric(res['ramp_low'], errors='coerce') if 'ramp_low' in res else low)
    steps = hours / rules.interval_hours if sparse and rules.interval_hours > 0 else 1.0
    if steps > 1.01 and 'ramp' in carry and 'ramp_low' in res and 'ramp_high' in res:     # one interval of ramp -> the whole step
        a, b = (pd.to_numeric(res[k], errors='coerce').to_numpy(float) for k in ('ramp_low', 'ramp_high'))
        low, high = pd.to_numeric(res['low'], errors='coerce').to_numpy(float), pd.to_numeric(res['high'], errors='coerce').to_numpy(float)
        ok = now_disp & np.isfinite(new) & np.isfinite(a) & np.isfinite(b) & np.isfinite(low) & np.isfinite(high) & (b >= a)   # carried or not: a range from the table is one interval wide too
        res['ramp_high'] = np.where(ok, np.clip(new + steps * (b - new), b, np.maximum(high, b)), b)       # never narrower than it was,
        res['ramp_low'] = np.where(ok, np.clip(new - steps * (new - a), np.minimum(low, a), a), a)        # never past a sustained limit
    if 'soc' in carry and inputs.storage is not None and previous._inputs.storage is not None and len(inputs.storage):
        st = inputs.storage.copy()
        held = previous._inputs.storage.set_index('resource')['soc']
        eff = previous._inputs.storage.set_index('resource')['efficiency'] if 'efficiency' in previous._inputs.storage else pd.Series(1.0, index=held.index)
        d = st['resource'].map(last).to_numpy(float)
        before = st['resource'].map(held).to_numpy(float)
        e = st['resource'].map(eff).fillna(1.0).to_numpy(float)
        energy = lambda mw: np.where(mw >= 0, mw, mw * e) * hours         # charging stores efficiency x energy
        ok = st['resource'].map(was_disp).fillna(False).to_numpy(bool)
        if 'soc' in anchor:                                                # the given soc, moved by what was done differently
            soc0 = told['soc'] if 'soc' in told else held
            before0 = st['resource'].map(soc0).to_numpy(float)
            d0 = st['resource'].map(out0).to_numpy(float) if out0 is not None else np.full(len(st), np.nan)
            ahead = np.where(np.isfinite(before) & np.isfinite(before0), before - before0, 0.0)
            spent = np.where(np.isfinite(d) & np.isfinite(d0), energy(d) - energy(d0), 0.0)
            after = st['soc'].to_numpy(float) + ahead - spent
            ok = np.isfinite(after)                                        # a battery nobody moved keeps the gap it had
        else:
            after = before - energy(d)
            ok = ok & np.isfinite(after)
        after = np.clip(after, st['soc_min'].to_numpy(float), st['soc_max'].to_numpy(float))
        st['soc'] = np.where(ok, after, st['soc'].to_numpy(float))
        out.storage = st
    out.notes['carried'] = tuple(carry)
    if anchor:
        out.notes['anchored'] = tuple(anchor)
        given = {'output': pd.Series(old, index=res['name'].to_numpy())}
        if inputs.storage is not None and len(inputs.storage):
            given['soc'] = pd.to_numeric(inputs.storage.set_index('resource')['soc'], errors='coerce')
        out.notes['given'] = given
    return out


def clear_sequence(intervals, rules=None, carry=CARRY, progress=False, anchor=(), sparse=False, parts=None):
    """Clear intervals in order, carrying state from each into the next.

        intervals   Inputs in time order (or callables returning Inputs, to build each one only when it is needed)
        rules       one rulebook, or a function time -> rulebook
        carry       which of 'output', 'ramp', 'soc' to carry forward. () clears every interval as given
        anchor      which of 'ramp', 'soc' to keep as a difference from the tables given (a past day's real ramp
                    ranges and state of charge) instead of rebuilding them at every step. See the module notes
        sparse      True, or the step in hours, when only some of the market's intervals are given and each stands
                    for the time until the next: ramp ranges and battery energy are sized for the whole step.
                    See the module notes
        parts       the parts every clearing is built from (see opensced.Part). Default: opensced.default_parts()
    The time between intervals is taken from their `time` when both have one. An interval that does not solve breaks
    the chain: the next one starts from its own tables. -> opensced.DayResult"""
    out, previous = {}, None
    items = list(intervals)
    for k, item in enumerate(items):
        x = item() if callable(item) else item
        r = rules(x.time) if callable(rules) else (rules or Rules())
        hours = None
        if previous is not None and x.time is not None and previous.time is not None:
            hours = (pd.Timestamp(x.time) - pd.Timestamp(previous.time)).total_seconds() / 3600
        step = None if sparse is False else hours if sparse is True else float(sparse)
        if hours is None and step is not None and previous is not None:
            hours = step                                                   # no times to measure it from: the step given
        x = carry_forward(x, previous, r, carry, hours, anchor, sparse=bool(sparse))
        if step is not None and step > r.interval_hours * 1.01:
            r = dataclasses.replace(r, interval_hours=step)                # a battery must cover the whole step
        res = clear(x, r, parts=parts)
        out[x.time if x.time is not None else k] = res
        previous = res if res.solved else None
        if progress and (k + 1 == len(items) or (k + 1) % 24 == 0):
            print(f'  cleared {k + 1:,} of {len(items):,} intervals', flush=True)
    return DayResult(out)
