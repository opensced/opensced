import numpy as np
import pandas as pd
import pytest

import opensced
from opensced import Part, clear, default_parts
from opensced.examples import GroupLimit, Import, three_bus, three_bus_rules, three_bus_with_reserves


def same(a, b):
    assert a.system_lambda == b.system_lambda and a.cost == b.cost
    pd.testing.assert_series_equal(a.dispatch, b.dispatch)
    pd.testing.assert_series_equal(a.shadow_prices, b.shadow_prices)
    if a.reserve_prices is not None or b.reserve_prices is not None:
        pd.testing.assert_series_equal(a.reserve_prices, b.reserve_prices)
        pd.testing.assert_frame_equal(a.reserve_awards, b.reserve_awards)


def test_the_default_parts_are_what_clear_uses():
    x, rules = three_bus_with_reserves(), three_bus_rules()
    same(clear(x, rules), clear(x, rules, parts=default_parts()))
    assert [p.name for p in default_parts()] == ['balance', 'reserves', 'storage', 'reserve_market', 'network']


def test_leaving_a_part_out_is_the_rulebook_switch():
    x, rules = three_bus_with_reserves(), three_bus_rules()
    for out, features in ((('network',), ('reserves', 'storage')), (('storage',), ('network', 'reserves')),
                          (('reserves', 'storage', 'reserve_market'), ('network',))):
        same(clear(x, rules, parts=[p for p in default_parts() if p.name not in out]), clear(x, rules.replace(features=features)))


def test_a_part_whose_needs_are_switched_off_is_left_out_with_them():
    class After(Part):
        name = 'after'
        needs = ('reserves',)

        def results(self, P, solution, S, inputs, rules):
            return {'after': True}

    x, rules = three_bus_with_reserves(), three_bus_rules()
    assert clear(x, rules, parts=[*default_parts(), After()]).extras == {'after': True}
    assert clear(x, rules.replace(features=('network',)), parts=[*default_parts(), After()]).extras == {}
    assert clear(three_bus(), rules, parts=[*default_parts(), After()]).extras == {}       # no reserve demand given


def test_a_loose_group_limit_changes_nothing():
    x = three_bus()
    out = clear(x, parts=[*default_parts(), GroupLimit(['wind', 'gas'], max_mw=1000)])
    same(out, clear(x))
    assert out.extras['group_limit'] == {'price': pytest.approx(0.0), 'over_mw': pytest.approx(0.0)}


def test_a_binding_group_limit_holds_the_group_and_has_a_price():
    x = three_bus()                                                    # wind 75 + gas 175 without the limit
    out = clear(x, parts=[*default_parts(), GroupLimit(['wind', 'gas'], max_mw=200)])
    assert out.dispatch['wind'] + out.dispatch['gas'] == pytest.approx(200)
    assert out.dispatch.sum() == pytest.approx(250) and out.system_lambda > clear(x).system_lambda
    assert out.extras['group_limit']['price'] > 0 and out.extras['group_limit']['over_mw'] == pytest.approx(0)


def test_a_group_limit_nothing_can_meet_prices_at_its_penalty():
    x = three_bus()                                                    # gas cannot go below 50 MW
    out = clear(x, parts=[*default_parts(), GroupLimit(['gas'], max_mw=20, penalty=700.0)])
    assert out.solved and out.dispatch['gas'] == pytest.approx(50)
    assert out.extras['group_limit']['over_mw'] == pytest.approx(30) and out.extras['group_limit']['price'] == pytest.approx(700)


def test_a_part_can_serve_demand():
    x = three_bus(line_limit=500)                                      # no congestion: gas sets the price
    base = clear(x)
    out = clear(x, parts=[*default_parts(), Import(max_mw=40, price=10.0)])
    assert out.extras['import_mw'] == pytest.approx(40) and out.dispatch.sum() == pytest.approx(210)
    assert out.system_lambda <= base.system_lambda and out.cost < base.cost
    dear = clear(x, parts=[*default_parts(), Import(max_mw=40, price=4000.0)])
    assert dear.extras['import_mw'] == pytest.approx(0) and dear.system_lambda == pytest.approx(base.system_lambda)


def test_a_part_can_ask_for_another_solve():
    class Hold(Part):
        """after the first solve, hold the import at half of what it took."""
        name = 'hold'
        needs = ('import',)

        def again(self, P, S, x, inputs, rules, passes):
            return None if passes else ({}, {P.start('import'): x[P.start('import')] / 2})

    out = clear(three_bus(line_limit=500), parts=[*default_parts(), Import(max_mw=40, price=10.0), Hold()])
    assert out.extras['import_mw'] == pytest.approx(20)


def test_parts_go_through_a_two_step_clearing_and_a_sequence():
    x, cap = three_bus(), GroupLimit(['wind', 'gas'], max_mw=200)
    two = clear(x, opensced.Rules(two_step=True), parts=[*default_parts(), cap])
    assert two.extras['group_limit']['price'] > 0 and two.step1.extras['group_limit']['price'] > 0
    day = opensced.clear_sequence([x, x], parts=[*default_parts(), cap])
    assert all(r.extras['group_limit']['price'] > 0 for r in day.results.values())


def test_a_bad_list_of_parts_says_what_is_wrong():
    x = three_bus()
    with pytest.raises(ValueError, match="first part must be named 'balance'"):
        clear(x, parts=default_parts()[1:])
    with pytest.raises(ValueError, match='two parts are named'):
        clear(x, parts=[*default_parts(), default_parts()[-1]])
    with pytest.raises(ValueError, match="'storage' needs \\['reserves'\\]"):
        clear(x, parts=[p for p in default_parts() if p.name != 'reserves'])
    with pytest.raises(TypeError, match='is not a part'):
        clear(x, parts=[*default_parts(), GroupLimit])                     # the class, not an instance
    with pytest.raises(ValueError, match='has no name'):
        clear(x, parts=[*default_parts(), Part()])
