"""clear(): one interval's inputs and a rulebook in, prices and dispatch out.

The clearing is one linear program, solved with HiGHS. It is built from parts (core/parts.py), whose maths is in
core/features:

  minimize    energy offer cost + reserve offer cost - value of reserves bought on the demand curves
              + shortage_price x shortfall - surplus_price x surplus + max_shadow_price x constraint violations
  subject to  the power balance, each resource's limits, reserve headroom, battery state of charge and the network

Prices are the program's duals: the system lambda from the power balance, each constraint's shadow price from its
row, each reserve product's clearing price from its demand row.
"""
import numpy as np
import pandas as pd

from opensced.core import tables
from opensced.core.features import balance, mitigation
from opensced.core.parts import check as check_parts, in_use
from opensced.core.program import Program
from opensced.core.result import Result
from opensced.core.rules import Rules


def _col(r, name, default):
    if name in r.columns:
        return pd.to_numeric(r[name], errors='coerce').to_numpy(float)
    return np.asarray(default, float) if not np.isscalar(default) else np.full(len(r), float(default))


def _prepare(inputs, rules, focus=None):
    """the resources table as arrays: where each resource starts, how far it may move, what it may carry."""
    r = inputs.resources.reset_index(drop=True)
    names = r['name'].to_numpy()
    low, high = _col(r, 'low', 0), _col(r, 'high', 0)
    ramp_low, ramp_high = _col(r, 'ramp_low', low), _col(r, 'ramp_high', high)
    ramp_low, ramp_high = np.where(np.isnan(ramp_low), low, ramp_low), np.where(np.isnan(ramp_high), high, ramp_high)
    output = np.nan_to_num(_col(r, 'output', 0.0))
    can = r['dispatchable'].fillna(False).to_numpy(bool) if 'dispatchable' in r else np.ones(len(r), bool)
    lo, hi = (ramp_low, ramp_high) if rules.dispatch_limits == 'ramp' else (np.fmax(ramp_low, low), np.fmin(ramp_high, high))
    disp = can & np.isfinite(lo) & np.isfinite(hi) & (hi >= lo)
    lo, hi = np.where(disp, lo, output), np.where(disp, hi, output)
    S = dict(n=len(r), table=r, names=names, at={n: i for i, n in enumerate(names)}, disp=disp, lo=lo, hi=hi, low=low, high=high,
             ramp_low=ramp_low, ramp_high=ramp_high, output=output)
    S['B'] = balance.blocks(S, inputs.energy_offers, rules, {S['at'][k]: v for k, v in focus.items() if k in S['at']} if focus else None)
    S['blocks_of'] = pd.Series(np.arange(len(S['B']))).groupby(S['B'].res.to_numpy()).apply(np.array).to_dict()
    return S


def clear(inputs, rules=None, check=True, parts=None):
    """Clear one interval.

        result = clear(inputs)                      # default rulebook: energy and network
        result = clear(inputs, rules=my_rules)
        result = clear(inputs, parts=[*opensced.default_parts(), MyPart()])

    inputs  an opensced.Inputs (see opensced.schema())
    rules   an opensced.Rules. Markets supply dated ones: opensced.market('ercot').rules.on('2026-08-12')
    check   validate the tables first. Turn off inside a loop once the inputs are known to be clean.
    parts   the parts the clearing is built from, in order (see opensced.Part). Default: opensced.default_parts()

    Reserves are cleared when the rulebook has products and inputs.reserve_demand is given. Constraints are enforced
    when inputs.constraints is given. -> opensced.Result"""
    rules = rules or Rules()
    if check:
        tables.validate(inputs, rules.product_names or None, rules.demand_names or None)
    parts = check_parts(parts)
    if not rules.two_step or inputs.mitigated:
        return _clear_once(inputs, rules, parts)
    first = _clear_once(mitigation.competitive_only(inputs), rules, parts)      # step 1: reference prices
    if not first.solved:
        return first
    first._inputs = inputs                                               # price resources with the full shift-factor table
    reference = first.resource_prices().rename('reference_price')
    second = _clear_once(inputs.copy(energy_offers=mitigation.mitigate(inputs, reference, rules), mitigated=True), rules, parts)
    second.reference_prices, second.step1 = reference, first
    return second


def _clear_once(inputs, rules, parts=None):
    """the program for the offers as given: solved, then solved again with each resource's curve cut finer around
    where it landed (rules.block_refine passes), so sloped offer curves are priced where they are actually met."""
    parts = check_parts(parts)
    result, focus, step = _solve(inputs, rules, None, parts), {}, rules.block_mw
    for _ in range(0 if rules.offer_curves == 'exact' else rules.block_refine):
        if not result.solved:
            break
        fine = step / rules.block_refine_factor
        lo, hi = result._range                                           # a resource at a limit is cut finer too: where its
        for name, mw in result.dispatch[hi - lo > rules.tolerance_mw].items():   # curve slopes away from the limit, the first
            focus.setdefault(name, []).append((float(mw), step, fine))   # coarse step may be all that kept it there
        result, step = _solve(inputs, rules, focus, parts), fine
    return result


FIELDS = ('shadow_prices', 'violations', 'reserve_awards', 'reserve_prices', 'reserve_bought')   # outputs Result has a place for


def _solve(inputs, rules, focus, parts):
    """one solve of the program: every part in use adds its variables, then its rows; the program is solved; every
    part reads its answers back."""
    S = _prepare(inputs, rules, focus)
    parts = in_use(parts, inputs, rules)
    for part in parts:
        part.prepare(S, inputs, rules)
    P = Program()
    for part in parts:
        part.variables(P, S, inputs, rules)
    for part in parts:
        part.rows(P, S, inputs, rules)
    eq, rhs = balance.equation(P, S, float(inputs.demand))
    sol = P.solve(eq, rhs, rules.solver, rules.solver_options)
    passes = 0
    while sol.status == 0:                                               # a part may ask for another solve with tighter bounds
        lower, upper = {}, {}
        for part in parts:
            more = part.again(P, S, sol.x, inputs, rules, passes)
            if more:
                lower.update(more[0]); upper.update(more[1])
        if not lower and not upper:
            break
        P.pin(lower, upper)
        again = P.solve(eq, rhs, rules.solver, rules.solver_options)
        if again.status != 0:
            break
        sol, passes = again, passes + 1
    none = pd.Series([], index=pd.Index([], name='constraint'), name='shadow_price', dtype=float)
    if sol.status != 0:
        cons = S.get('cons')
        nan = none if cons is None else pd.Series(np.nan, index=pd.Index(cons['name'].to_numpy(), name='constraint'), name='shadow_price')
        return Result(solved=False, status=str(sol.message), system_lambda=float('nan'), rules=rules, time=inputs.time,
                      shadow_prices=nan, _inputs=inputs)
    start, nb = P.start('energy'), len(S['B'])
    p = S['lo'].copy()
    np.add.at(p, S['B'].res.to_numpy(), sol.x[start:start + nb])
    slack = P.start('slack')
    out, extras = {'shadow_prices': none}, {}
    for part in parts:
        for key, value in (part.results(P, sol, S, inputs, rules) or {}).items():
            (out if key in FIELDS else extras)[key] = value
    lam = float(sol.eqlin.marginals[0])
    cap, prices = rules.cap, out.get('reserve_prices')
    uncapped = {'system_lambda': lam, 'reserve_prices': prices}
    if cap is not None and prices is not None:                           # prices are capped after the solve
        out['reserve_prices'] = prices.clip(upper=cap)
    res = Result(
        solved=True, status='ok', system_lambda=lam if cap is None else min(lam, cap), uncapped=uncapped, rules=rules, time=inputs.time,
        dispatch=pd.Series(p, index=pd.Index(S['names'], name='resource'), name='mw'),
        shortfall=float(sol.x[slack]), surplus=float(sol.x[slack + 1]), cost=float(sol.fun), extras=extras, _inputs=inputs, **out)
    res._range = (S['lo'], S['hi'])
    return res
