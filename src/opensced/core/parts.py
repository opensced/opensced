"""The parts a clearing is built from, and how to add your own.

A clearing is one program. Each part adds its variables and rows to it; the program is solved once; each part then
reads its own answers back. clear() takes the list of parts to use:

    opensced.clear(inputs, rules)                                              # the default parts
    opensced.clear(inputs, rules, parts=[*opensced.default_parts(), MyPart()])   # and one of your own

The default parts, in the order they build the program:

    balance          energy offer blocks and the power balance (always needed)
    reserves         reserve awards and what each resource's limits and ramp leave room for
    storage          battery state of charge under energy and reserve awards
    reserve_market   reserve offers, the reserve demand curves and the limits on groups of products
    network          transmission constraints and node prices

A part of your own is a class with a name and any of the methods below. Every method gets the same things:

    P        the program being built (opensced.core.program.Program): P.add(name, cost, upper) adds variables,
             P.row(cols, vals, rhs) adds `sum(vals x variables[cols]) <= rhs`, P.in_balance(cols, vals) puts
             variables into the power balance
    S        what the parts share about the interval: the resources as arrays (S['names'], S['lo'], S['hi'], ...),
             the energy blocks S['B'] and S['blocks_of'][resource index], and whatever earlier parts left there
    inputs   the interval's opensced.Inputs. Tables of your own go in inputs.notes
    rules    the rulebook

A worked example is in docs/parts.md.
"""
import numpy as np
import pandas as pd

from opensced.core.features import balance, network, reserves, storage


class Part:
    """One part of a clearing. Subclass it, give it a `name`, and write the methods you need.

    name     unique in the list of parts; also the key of its outputs in result.extras
    needs    names of parts that must come before it in the list. When the rulebook or the interval's tables switch
             one of them off, this part is left out with it"""
    name = ''
    needs = ()

    def active(self, inputs, rules):
        """Is this part used for this interval? Return False when its tables are missing or the rulebook turns it off."""
        return True

    def prepare(self, S, inputs, rules):
        """Read this part's tables into S, before any variable is added."""

    def variables(self, P, S, inputs, rules):
        """Add this part's variables: P.add(name, cost, upper). Every variable runs from 0 to its upper bound."""

    def rows(self, P, S, inputs, rules):
        """Add this part's rows: P.row(cols, vals, rhs). Keep the row index P.row returns to read its dual back."""

    def again(self, P, S, x, inputs, rules, passes):
        """Called after each solve with the solution x. Return (lower, upper) dicts of variable index -> new bound to
        solve once more with those bounds, or None when the solution stands. `passes` counts the solves so far."""
        return None

    def results(self, P, solution, S, inputs, rules):
        """-> {name: value} read from the solution: solution.x holds the variables, -solution.ineqlin.marginals[row]
        is a row's price. They are kept on the result as result.extras[name]."""
        return {}

    def __repr__(self):
        return f'<part {self.name}>'


class Balance(Part):
    name = 'balance'

    def variables(self, P, S, inputs, rules):
        balance.variables(P, S, rules)


class Reserves(Part):
    name = 'reserves'
    needs = ('balance',)

    def active(self, inputs, rules):
        return rules.has('reserves') and bool(rules.products) and inputs.reserve_demand is not None

    def prepare(self, S, inputs, rules):
        S['cap'], S['OB'] = reserves.limits(S, inputs, rules)

    def variables(self, P, S, inputs, rules):
        reserves.award_variables(P, S, rules)

    def rows(self, P, S, inputs, rules):
        reserves.resource_rows(P, S, rules)

    def results(self, P, solution, S, inputs, rules):
        cols = {}
        for name in rules.product_names:
            st, ln = P.var[f'r_{name}']
            a = np.zeros(S['n'])
            a[S['rv'][name]] = solution.x[st:st + ln]
            cols[name] = a
        awards = pd.DataFrame(cols, index=pd.Index(S['names'], name='resource'))
        return {'reserve_awards': awards[(awards.abs() > 1e-9).any(axis=1)]}


class Storage(Part):
    name = 'storage'
    needs = ('reserves',)

    def active(self, inputs, rules):
        return rules.has('storage')

    def prepare(self, S, inputs, rules):
        storage.state(S, inputs, rules.storage_charge_efficiency)

    def variables(self, P, S, inputs, rules):
        storage.variables(P, S, rules)

    def rows(self, P, S, inputs, rules):
        storage.rows(P, S, rules)

    def again(self, P, S, x, inputs, rules, passes):
        if not rules.storage_charge_offset or passes >= rules.storage_passes or not S['esr'].any():
            return None
        return storage.settle_direction(P, S, x, rules)                  # one battery, one direction


class ReserveMarket(Part):
    name = 'reserve_market'
    needs = ('reserves',)

    def variables(self, P, S, inputs, rules):
        reserves.offer_variables(P, S, rules)
        reserves.demand_variables(P, S, inputs, rules)

    def rows(self, P, S, inputs, rules):
        reserves.offer_rows(P, S)
        reserves.demand_rows(P, S, inputs, rules)

    def results(self, P, solution, S, inputs, rules):
        duals = solution.ineqlin.marginals
        prices = pd.Series({name: float(-duals[S['reserve_rows'][name]]) for name in rules.demand_names}, name='price')
        bought = pd.Series({name: float(solution.x[P.var[f'q_{name}'][0]:sum(P.var[f'q_{name}'])].sum()) for name in rules.demand_names}, name='mw')
        return {'reserve_prices': prices, 'reserve_bought': bought}


class Network(Part):
    name = 'network'
    needs = ('balance',)

    def active(self, inputs, rules):
        return rules.has('network') and inputs.constraints is not None and len(inputs.constraints) > 0

    def prepare(self, S, inputs, rules):
        S['cons'], S['sf'] = network.matrix(S, inputs, rules.shift_factor_cutoff)

    def variables(self, P, S, inputs, rules):
        network.variables(P, S)

    def rows(self, P, S, inputs, rules):
        network.rows(P, S)

    def results(self, P, solution, S, inputs, rules):
        names = pd.Index(S['cons']['name'].to_numpy(), name='constraint')
        duals, v = solution.ineqlin.marginals, P.start('violation')
        return {'shadow_prices': pd.Series([float(-duals[k]) for k in S['net_rows']], index=names, name='shadow_price', dtype=float),
                'violations': pd.Series(solution.x[v:v + len(names)], index=names, name='violation_mw')}


def default_parts():
    """The parts clear() uses when none are given, in order. Add to the list, leave one out, or put your own in
    place of one: opensced.clear(inputs, rules, parts=[*opensced.default_parts(), MyPart()])."""
    return [Balance(), Reserves(), Storage(), ReserveMarket(), Network()]


def check(parts):
    """The list of parts, checked: every part named once, the balance first, and each part after the parts it needs."""
    parts = default_parts() if parts is None else list(parts)
    if not parts or getattr(parts[0], 'name', None) != 'balance':
        raise ValueError("the first part must be named 'balance': it adds the energy offers and the power balance every other part builds on")
    seen = []
    for p in parts:
        if not isinstance(p, Part):
            raise TypeError(f'{p!r} is not a part. Pass instances, e.g. parts=[*opensced.default_parts(), MyPart()]')
        if not p.name:
            raise ValueError(f'{type(p).__name__} has no name: give the class a `name`')
        if p.name in seen:
            raise ValueError(f'two parts are named {p.name!r}. To put your own in place of a default part, leave the default out')
        missing = [n for n in p.needs if n not in seen]
        if missing:
            raise ValueError(f'part {p.name!r} needs {missing} before it in the list of parts. Put {missing} first, or leave {p.name!r} out too')
        seen.append(p.name)
    return parts


def in_use(parts, inputs, rules):
    """The parts that take part in this interval: switched on, and so is everything they need."""
    on = []
    for p in parts:
        if all(n in [q.name for q in on] for n in p.needs) and p.active(inputs, rules):
            on.append(p)
    return on
