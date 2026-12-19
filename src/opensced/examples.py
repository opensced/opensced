"""Small made-up cases that run with no data. Start here.

    case = opensced.examples.three_bus()
    print(opensced.clear(case))

GroupLimit and Import are two small parts of a clearing to copy from when writing your own (docs/parts.md):

    cap = opensced.examples.GroupLimit(['wind', 'gas'], max_mw=200)
    result = opensced.clear(case, parts=[*opensced.default_parts(), cap])
    result.extras['group_limit']
"""
import numpy as np
import pandas as pd

from opensced.core.parts import Part
from opensced.core.rules import Product, Rules
from opensced.core.tables import Inputs


def three_bus(demand=250.0, line_limit=80.0):
    """Three nodes, three generators, one battery, one line that can bind.

        WEST   wind, 150 MW at $5            cheap, behind the line
        NORTH  gas,  200 MW at $30-$40       mid-priced
        CITY   peaker, 100 MW at $90         at the load; and a 40 MW battery

    The line WEST->CITY carries 0.6 of what WEST injects, 0.2 of what NORTH injects and nothing from CITY. With the
    default 80 MW limit the wind cannot all get out: the line binds and the three nodes clear at different prices.
    Try three_bus(line_limit=500) to see one price everywhere."""
    resources = pd.DataFrame([
        {'name': 'wind', 'low': 0.0, 'high': 150.0, 'kind': 'generator'},
        {'name': 'gas', 'low': 50.0, 'high': 200.0, 'kind': 'generator'},
        {'name': 'peaker', 'low': 0.0, 'high': 100.0, 'kind': 'generator'},
        {'name': 'battery', 'low': -40.0, 'high': 40.0, 'kind': 'storage'},
    ])
    energy_offers = pd.DataFrame([
        {'resource': 'wind', 'mw': 0.0, 'price': 5.0}, {'resource': 'wind', 'mw': 150.0, 'price': 5.0},
        {'resource': 'gas', 'mw': 50.0, 'price': 30.0}, {'resource': 'gas', 'mw': 200.0, 'price': 40.0},
        {'resource': 'peaker', 'mw': 0.0, 'price': 90.0}, {'resource': 'peaker', 'mw': 100.0, 'price': 90.0},
        {'resource': 'battery', 'mw': -40.0, 'price': 20.0}, {'resource': 'battery', 'mw': 0.0, 'price': 20.0},
        {'resource': 'battery', 'mw': 0.0, 'price': 60.0}, {'resource': 'battery', 'mw': 40.0, 'price': 60.0},
    ])
    constraints = pd.DataFrame([{'name': 'WEST-CITY', 'limit': float(line_limit), 'flow': 0.0, 'max_shadow_price': 3500.0}])
    shift_factors = pd.DataFrame([[0.6, 0.2, 0.0]], index=['WEST-CITY'], columns=['WEST', 'NORTH', 'CITY'])
    resource_nodes = {'wind': 'WEST', 'gas': 'NORTH', 'peaker': 'CITY', 'battery': 'CITY'}
    return Inputs(resources=resources, demand=float(demand), energy_offers=energy_offers, constraints=constraints,
                  shift_factors=shift_factors, resource_nodes=resource_nodes)


def three_bus_rules():
    """A rulebook for three_bus_with_reserves(): one upward reserve product."""
    return Rules(name='example/three-bus', shortage_price=5000.0, block_mw=5.0, interval_hours=5 / 60,
                 products=(Product('Reserve', 'up', duration_hours=1.0),))


def three_bus_with_reserves(demand=250.0, line_limit=80.0, reserve_mw=60.0):
    """three_bus() plus a reserve requirement, to see energy and reserves compete for the same headroom.

    The system values the first `reserve_mw` of reserve at $200 a MW. The gas unit, the peaker and the battery can
    carry it. Clear it with opensced.examples.three_bus_rules()."""
    case = three_bus(demand, line_limit)
    case.storage = pd.DataFrame([{'resource': 'battery', 'soc': 60.0, 'soc_min': 0.0, 'soc_max': 80.0}])
    case.reserve_limits = pd.DataFrame([{'resource': r, 'product': 'Reserve', 'mw': mw}
                                        for r, mw in (('gas', 50.0), ('peaker', 100.0), ('battery', 40.0))])
    case.reserve_demand = pd.DataFrame([{'product': 'Reserve', 'mw': 0.0, 'price': 200.0},
                                        {'product': 'Reserve', 'mw': float(reserve_mw), 'price': 200.0}])
    return case


class GroupLimit(Part):
    """A part of a clearing: the resources named produce at most `max_mw` together. A MW over costs `penalty`, so a
    limit nothing can meet prices at the penalty instead of leaving the program without a solution.

        sum of the group's output - over <= max_mw                (its dual is the limit's price)

    result.extras['group_limit'] holds the limit's price in $/MWh and the MW over it."""
    name = 'group_limit'
    needs = ('balance',)

    def __init__(self, resources, max_mw, penalty=5000.0):
        self.resources, self.max_mw, self.penalty = list(resources), float(max_mw), float(penalty)

    def variables(self, P, S, inputs, rules):
        P.add('group_over', [self.penalty], [np.inf])

    def rows(self, P, S, inputs, rules):
        group = [S['at'][n] for n in self.resources if n in S['at']]
        blocks = [int(b) for i in group for b in S['blocks_of'].get(i, ())]    # a block is MW above the resource's floor,
        floor = float(sum(S['lo'][i] for i in group))                          # so the floors come off the limit
        S['group_row'] = P.row(blocks + [P.start('group_over')], [1.0] * len(blocks) + [-1.0], self.max_mw - floor)

    def results(self, P, solution, S, inputs, rules):
        return {'group_limit': {'price': float(-solution.ineqlin.marginals[S['group_row']]),
                                'over_mw': float(solution.x[P.start('group_over')])}}


class Import(Part):
    """A part of a clearing: up to `max_mw` can be bought from outside at `price`. It serves demand like any resource,
    so it sets the system lambda when it is the last MW bought. result.extras['import_mw'] holds the MW bought."""
    name = 'import'
    needs = ('balance',)

    def __init__(self, max_mw, price):
        self.max_mw, self.price = float(max_mw), float(price)

    def variables(self, P, S, inputs, rules):
        P.in_balance([P.add('import', [self.price], [self.max_mw])], [1.0])

    def results(self, P, solution, S, inputs, rules):
        return {'import_mw': float(solution.x[P.start('import')])}
