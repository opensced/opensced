import numpy as np
import pandas as pd
import pytest

import opensced
from opensced import Inputs


def fleet(specs, hours=24):
    """specs: {unit: dict(low, high, price, start_cost, min_on, min_off, ...)} the same in every hour"""
    rows = []
    for u, s in specs.items():
        for h in range(hours):
            v = {k: (x[h] if isinstance(x, (list, tuple)) else x) for k, x in s.items()}
            rows.append(dict(unit=u, hour=h, low=v['low'], high=v['high'], price_1=v['price'], price_2=v['price'],
                             **{k: x for k, x in v.items() if k not in ('low', 'high', 'price')}))
    return pd.DataFrame(rows)


def system(demand, **cols):
    return pd.DataFrame({'hour': range(len(demand)), 'demand': demand, **cols})


UNITS = {'base': dict(low=40.0, high=100.0, price=20.0, start_cost=5000.0, min_on=8, min_off=8, on=True),
         'peak': dict(low=10.0, high=60.0, price=90.0, start_cost=100.0, on=False)}


def test_the_dear_unit_is_on_only_when_the_cheap_one_is_not_enough():
    demand = [80.0] * 16 + [140.0] * 4 + [80.0] * 4
    s = opensced.commit(fleet(UNITS), system(demand))
    assert s.on.loc['base'].all()
    assert s.on.loc['peak'].tolist() == [False] * 16 + [True] * 4 + [False] * 4
    assert s.hours.shortage.sum() == pytest.approx(0.0)
    assert s.output.loc['base', 17] == pytest.approx(100.0) and s.output.loc['peak', 17] == pytest.approx(40.0)
    assert 'units' in repr(s)


def test_a_unit_that_starts_stays_on_for_its_minimum_time():
    units = dict(UNITS, peak=dict(UNITS['peak'], min_on=6))
    demand = [80.0] * 16 + [140.0] * 2 + [80.0] * 6
    s = opensced.commit(fleet(units), system(demand), look=0)
    on = s.on.loc['peak'].to_numpy()
    assert on[16] and on[17] and on.sum() == 6                           # needed for two hours, on for six


def test_a_plant_taken_out_by_the_data_comes_back_when_it_is_available():
    out = [True] * 10 + [False] * 3 + [True] * 11                        # out for hours 10-12
    units = {'base': dict(low=40.0, high=100.0, price=20.0, start_cost=100.0, min_on=24, min_off=24, on=True, available=out),
             'peak': dict(low=0.0, high=100.0, price=300.0, on=True)}
    s = opensced.commit(fleet(units), system([80.0] * 24))
    assert s.on.loc['base'].tolist() == out                              # no 24 hours off after an outage it did not choose


def test_a_plant_inside_its_minimum_time_going_in_is_held():
    units = dict(UNITS, peak=dict(UNITS['peak'], min_on=6, min_off=6, on=True, hours_on_before=2))
    s = opensced.commit(fleet(units), system([80.0] * 24), look=0)
    assert s.on.loc['peak'].tolist() == [True] * 4 + [False] * 20         # not needed, but on for the four hours that remain
    units = dict(UNITS, peak=dict(UNITS['peak'], min_on=6, min_off=6, on=False, on_before=False, hours_off_before=1))
    s = opensced.commit(fleet(units), system([140.0] * 24), look=0)
    assert s.on.loc['peak'].tolist() == [False] * 5 + [True] * 19        # needed at once, but off for the five hours that remain


def test_a_start_is_not_worth_it_for_a_small_saving():
    units = {'a': dict(low=0.0, high=100.0, price=30.0, on=True), 'b': dict(low=0.0, high=100.0, price=29.0, start_cost=1e6, on=False)}
    s = opensced.commit(fleet(units), system([80.0] * 24))
    assert not s.on.loc['b'].any()                                       # $1 a MWh cheaper never pays a $1,000,000 start
    cheap = dict(units, b=dict(units['b'], start_cost=10.0))
    assert opensced.commit(fleet(cheap), system([80.0] * 24)).on.loc['b'].all()


def test_only_one_configuration_of_a_plant_is_on():
    units = {'cc_1': dict(low=20.0, high=50.0, price=25.0, plant='cc', on=True), 'cc_2': dict(low=60.0, high=100.0, price=22.0, plant='cc', on=False),
             'last': dict(low=0.0, high=200.0, price=500.0, on=True)}
    s = opensced.commit(fleet(units), system([45.0] * 12 + [120.0] * 12))
    both = s.on.loc['cc_1'] & s.on.loc['cc_2']
    assert not both.any()
    assert s.on.loc['cc_1', 3] and s.on.loc['cc_2', 15]                  # the small configuration by night, the large one by day


def test_fixed_out_and_must_run_units_are_not_decided():
    units = {'kept': dict(low=0.0, high=50.0, price=10.0, fixed=True, on=[True] * 12 + [False] * 12, output=[30.0] * 12 + [0.0] * 12),
             'gone': dict(low=0.0, high=500.0, price=1.0, available=False, on=False),
             'steam': dict(low=10.0, high=40.0, price=200.0, must_run=True, on=False),
             'free': dict(low=0.0, high=200.0, price=50.0, on=True)}
    s = opensced.commit(fleet(units), system([100.0] * 24))
    assert s.on.loc['kept'].tolist() == [True] * 12 + [False] * 12 and not s.decided.loc['kept'].any()
    assert not s.on.loc['gone'].any() and s.on.loc['steam'].all()
    assert s.output.loc['free', 0] == pytest.approx(60.0) and s.output.loc['free', 20] == pytest.approx(90.0)   # 100 - kept - steam at its minimum


def test_reserves_keep_a_unit_on_that_energy_alone_would_not():
    units = {'a': dict(low=0.0, high=100.0, price=20.0, on=True, cap_Up=0.0), 'b': dict(low=10.0, high=60.0, price=80.0, start_cost=50.0, on=False, cap_Up=50.0)}
    assert not opensced.commit(fleet(units), system([80.0] * 24)).on.loc['b'].any()
    s = opensced.commit(fleet(units), system([80.0] * 24, need_Up=[30.0] * 24))
    assert s.on.loc['b'].all() and s.hours.reserve_short.sum() == pytest.approx(0.0)
    quick = dict(units, b=dict(units['b'], offline_Up=50.0))
    assert not opensced.commit(fleet(quick), system([80.0] * 24, need_Up=[30.0] * 24)).on.loc['b'].any()    # it can give it while off


def test_a_battery_moves_solar_into_the_evening():
    units = {'gas': dict(low=20.0, high=100.0, price=60.0, start_cost=10.0, on=True)}
    sun = [0.0] * 8 + [150.0] * 8 + [0.0] * 8
    plain = opensced.commit(fleet(units), system([80.0] * 24, renewable=sun))
    assert plain.hours.curtailed[8:16].sum() == pytest.approx(8 * 70.0)
    s = opensced.commit(fleet(units), system([80.0] * 24, renewable=sun, battery_power=[50.0] * 24, battery_charge=[50.0] * 24, battery_room=[300.0] * 24))
    assert s.hours.battery_charge[8:16].sum() > 300.0 and s.hours.battery_discharge[16:].sum() > 200.0
    assert s.cost < plain.cost


def test_the_highest_net_demand_inside_the_hour_keeps_a_unit_on():
    units = {'gas': dict(low=10.0, high=100.0, price=60.0, start_cost=10.0, on=True), 'gas2': dict(low=10.0, high=100.0, price=65.0, start_cost=10.0, on=True)}
    sun = [0.0] * 8 + [200.0] * 8 + [0.0] * 8
    peak = [150.0 - r for r in sun]
    peak[8] = 120.0                                                      # the sun rises inside hour 8: on average it covers demand, at the start it does not
    sy = system([150.0] * 24, renewable=sun, net_peak=peak)
    plain = opensced.commit(fleet(units), sy, within_hour=False, look=0)
    assert int(plain.on[8].sum()) == 0                                   # planned on the hour's average: both off on the hour
    s = opensced.commit(fleet(units), sy, look=0)
    assert int(s.on[8].sum()) == 2 and int(s.on[9].sum()) == 0           # 120 MW at the start of the hour needs both
    assert s.hours.peak_short.sum() == pytest.approx(0.0)


def test_tables_are_checked():
    with pytest.raises(ValueError, match='price_1'):
        opensced.commit(fleet(UNITS).drop(columns=['price_1', 'price_2']), system([80.0] * 24))
    with pytest.raises(ValueError, match='hours must be'):
        opensced.commit(fleet(UNITS), system([80.0] * 24).iloc[1:])
    with pytest.raises(ValueError, match='more than one row'):
        opensced.commit(pd.concat([fleet(UNITS)] * 2), system([80.0] * 24))


def interval(hour, on):
    """one interval in which `peak` is on or off as the tables say"""
    res = pd.DataFrame({'name': ['base', 'peak'], 'low': [40.0, 10.0 if on else 0.0], 'high': [100.0, 60.0 if on else 0.0], 'output': [80.0, 20.0 if on else 0.0],
                        'dispatchable': [True, on]})
    off = pd.DataFrame({'resource': ['base', 'base', 'peak', 'peak'], 'mw': [40.0, 100.0, 10.0, 60.0], 'price': [20.0, 20.0, 90.0, 90.0]})
    return Inputs(res, 140.0 if 16 <= hour < 20 else 80.0, off, time=pd.Timestamp(f'2026-01-01 {hour:02d}:00'))


def test_a_schedule_switches_units_on_and_off_in_an_interval():
    s = opensced.commit(fleet(UNITS), system([80.0] * 16 + [140.0] * 4 + [80.0] * 4))
    started = opensced.apply_schedule(interval(17, on=False), s)
    r = started.resources.set_index('name')
    assert started.notes['schedule']['turned_on'] == 1 and r.at['peak', 'dispatchable'] and r.at['peak', 'high'] == pytest.approx(60.0)
    out = opensced.clear(started)
    assert out.dispatch['peak'] == pytest.approx(40.0) and out.system_lambda == pytest.approx(90.0)
    stopped = opensced.apply_schedule(interval(3, on=True), s)
    assert stopped.notes['schedule']['turned_off'] == 1
    assert opensced.clear(stopped).dispatch['peak'] == pytest.approx(0.0)
    same = opensced.apply_schedule(interval(17, on=True), s)
    assert same.notes['schedule'] == dict(turned_on=0, turned_off=0, on_mw=0.0, off_mw=0.0)
    with pytest.raises(ValueError, match='time'):
        opensced.apply_schedule(interval(3, on=True).copy(time=None), s)


def test_a_battery_with_offers_sells_only_when_the_price_reaches_them():
    units = {'gas': dict(low=20.0, high=100.0, price=60.0, start_cost=10.0, on=True),
             'peak': dict(low=5.0, high=60.0, price=200.0, start_cost=10.0, on=False)}
    demand = [80.0] * 16 + [130.0] * 4 + [80.0] * 4
    sy = system(demand, battery_power=[50.0] * 24, battery_charge=[50.0] * 24, battery_room=[300.0] * 24, battery_energy=[200.0] * 24)
    free = opensced.commit(fleet(units), sy)
    assert free.hours.battery_discharge[16:20].sum() == pytest.approx(120.0) and not free.on.loc['peak'].any()
    dear = pd.DataFrame([dict(hour=h, mw=50.0, price=500.0) for h in range(24)] + [dict(hour=h, mw=-50.0, price=0.0) for h in range(24)])
    s = opensced.commit(fleet(units), sy, storage=dear)                      # it asks $500: the $200 unit is started in its place
    assert s.hours.battery_discharge.sum() == pytest.approx(0.0) and s.on.loc['peak', 16:19].all()
    fair = dear.assign(price=lambda d: d.price.where(d.mw < 0, 100.0))
    s = opensced.commit(fleet(units), sy, storage=fair)                      # at $100 it is used before the $200 unit
    assert s.hours.battery_discharge[16:20].sum() == pytest.approx(120.0) and not s.on.loc['peak'].any()
    with pytest.raises(ValueError, match='storage'):
        opensced.commit(fleet(units), sy, storage=dear.drop(columns='price'))


def test_a_line_limit_keeps_the_cheap_unit_down_and_starts_another():
    units = {'far': dict(low=20.0, high=150.0, price=20.0, start_cost=10.0, on=True),
             'near': dict(low=10.0, high=80.0, price=70.0, start_cost=10.0, on=False)}
    demand = [100.0] * 24
    plain = opensced.commit(fleet(units), system(demand))
    assert plain.output.loc['far'].tolist() == pytest.approx([100.0] * 24) and not plain.on.loc['near'].any()
    limits = pd.DataFrame([dict(hour=h, constraint='line', room=0.0, price=3000.0) for h in range(24)])
    factors = pd.DataFrame([dict(hour=h, constraint='line', unit='far', factor=0.5, output=60.0) for h in range(24)])
    s = opensced.commit(fleet(units), system(demand), network=(limits, factors))   # the line was full with `far` at 60 MW
    assert s.output.loc['far'].max() == pytest.approx(60.0) and s.output.loc['near'].min() == pytest.approx(40.0)
    assert s.hours.over_limit.sum() == pytest.approx(0.0)
    batt = pd.concat([factors, pd.DataFrame([dict(hour=h, constraint='line', unit=opensced.core.commit.BATTERIES, factor=-0.5, output=0.0) for h in range(24)])])
    sy = system(demand, battery_power=[30.0] * 24, battery_charge=[30.0] * 24, battery_room=[1000.0] * 24, battery_energy=[1000.0] * 24)
    s = opensced.commit(fleet(units), sy, network=(limits, batt))                  # discharging on the far side of the line makes room on it
    assert s.output.loc['far'].max() > 60.0 + 1.0
