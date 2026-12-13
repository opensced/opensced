# Commitment

Clearing an interval takes each unit's status as given: a unit that was off stays off. Commitment decides it. For one
day, hour by hour, it picks which units are on so that demand and reserves are covered at the lowest cost.

It is an optimisation and nothing else. No unit is on or off because of what it did on other days.

```python
ercot = opensced.market('ercot')
day = ercot.read_day('my_data/2026-08-12')
out = ercot.clear_day(day, shift_factors=sf, resource_nodes=nodes, carry=('output', 'ramp', 'soc'), commit=True)
out.schedule            # what was decided
out.schedule.on         # unit x hour, True where the unit is on
out.schedule.hours      # by hour: capacity on, shortage, curtailment, battery charge and discharge
```

`commit=True` does three things: builds the tables from the day's files, solves the schedule, and puts its on/off into
every interval before it is cleared. Each step is also a function of its own:

```python
units, system = day.commitment_tables()                    # the day as two tables
extras = day.commitment_extras(sf, nodes)                  # optional: the battery fleet's offers, the day's line limits
schedule = opensced.commit(units, system, **extras)        # the schedule
inputs = day.apply_schedule(day.inputs(time), schedule)    # one interval with the schedule's on/off
```

`clear_day(..., commit=True)` passes the extras by itself. `commit=dict(storage=False)` or `commit=dict(network=False)`
plans without one of them.

Use the functions when the fleet or the demand is not the one in the files: edit the tables, or build your own, and
pass the schedule back with `clear_day(day, commit=schedule)`.

## The two tables

`units` has one row per unit and hour.

| Column | Meaning | Default |
|---|---|---|
| `unit`, `hour` | The unit, and the clock hour, 0 to 23 | Required |
| `low`, `high` | MW at minimum and maximum output | Required |
| `price_1`, `price_2`, ... | $/MWh on equal steps of output between `low` and `high`. Any number of steps, the same for every unit | Required |
| `min_cost` | $/MWh of output at `low` | `price_1` |
| `start_cost` | $ per start | 0 |
| `min_on`, `min_off` | Hours a plant stays on once started, and off once stopped | 1 |
| `plant` | Units of one plant of which at most one is on (a combined cycle's configurations) | Each unit is its own plant |
| `available` | False: out, cannot be on | True |
| `fixed` | True: kept as given, on or off as `on` says and at `output` | False |
| `on`, `output` | What the unit did. Read where `fixed`; `on` in the first hour is where the day starts from | Off, 0 |
| `on_before` | On going into the first hour, where that differs from `on` there | `on` in the first hour |
| `must_run` | True: on whenever available | False |
| `cap_<product>` | MW of a reserve product the unit can carry while on | 0 |
| `offline_<product>` | MW of the product it can carry while off | 0 |

`system` has one row per hour.

| Column | Meaning | Default |
|---|---|---|
| `hour` | 0 to 23, none missing | Required |
| `demand` | MW to be met by the units, wind, solar and batteries in the tables | Required |
| `renewable` | MW wind and solar can give | 0 |
| `net_peak` | The highest demand less wind and solar inside the hour | `demand - renewable` |
| `battery_power`, `battery_charge` | MW the battery fleet can discharge and charge | 0 |
| `battery_room` | MWh between the fleet's lowest and highest state of charge | 0 |
| `battery_energy` | MWh held at the start of the hour. Only the first hour is read | 0 |
| `flexible_mw`, `flexible_bid` | Load that buys only below its bid, and the bid | 0 |
| `need_<product>` | MW of a reserve product required. The products are whatever `need_` columns the table has | None |

## What the schedule holds

One mixed-integer program for the day, solved with HiGHS through scipy. It is hourly.

**Energy.** In every hour,

    units on at their minimum + dispatch above it on their offer steps
    + wind and solar - curtailment + battery discharge - battery charge
    - flexible load served + shortage - surplus  =  demand - output of the units kept as given

**Cost.** Start cost for every start, `min_cost x low` for every hour on, the step prices for dispatch above the
minimum, and penalties: `shortage_price` ($5,000) per MWh of demand not met, `surplus_price` ($500) per MWh nobody
takes, `reserve_price` ($1,000) per MWh of a product not covered, `battery_cost` ($1) per MWh discharged.

**Plants.** A plant with several configurations has at most one on. Starts, stops and minimum times are the plant's,
not the configuration's. A plant with a `fixed` hour keeps what it did there and may change configuration freely.

**Minimum times.** A plant that starts is on for at least `min_on` hours, and one that stops is off for at least
`min_off`.

**Reserves.** Each product is covered by units that are on, up to their `cap_`; units that are off and can give it
from there, up to their `offline_`; and batteries. Energy and reserves share a unit's room between `low` and `high`.
A battery's discharge and reserves share its power, and each MW of reserve needs `battery_reserve_hours` of energy
behind it.

**Batteries.** One fleet. Energy held moves by `battery_efficiency x charge - discharge` each hour and stays inside
`battery_room`. With a `storage` table (`hour`, `mw`, `price`) the fleet sells and buys on its own offers: a row with
`mw` above 0 is MW it discharges at that price or more, a row below 0 is MW it charges at that price or less. Without
the table it discharges at `battery_cost` and charges whenever that lowers the day's cost, which plans on energy the
batteries will not give at the prices they ask.

**Lines.** With `network=(limits, factors)`, every line limit of the hour holds:

    sum over units of factor x (MW - output) + fleet factor x (discharge - charge - output)  <=  room + MW over

`limits` has `hour`, `constraint`, `room` (limit less flow) and `price` per MW over. `factors` has `hour`,
`constraint`, `unit`, `factor` and `output`, the MW the unit was at when the flow was measured. The unit named
`opensced.core.commit.BATTERIES` is the battery fleet. Units kept as given, and anything not in the table (wind and
solar among them), are taken to do what they did. Without the table the schedule counts on cheap capacity behind a
full line that the intervals cannot use.

**Inside the hour.** The hour's highest net demand, `net_peak`, must be coverable by the units that are on, at their
maximum, plus battery power that has half an hour of energy behind it. What is left uncovered costs a quarter of
`shortage_price` per MW.

This last requirement is there for one reason. An hourly schedule plans on the hour's average wind and solar. In the
hour the sun rises, the average is far above what solar gives in the first minutes of the hour, so the schedule
switches units off on the hour, before the sun has risen, and the price jumps for one interval. With much more solar
than today this happens on most mornings. `within_hour=False` turns the requirement off.

**The end of the day.** The horizon is the day plus `look` more hours (24), which are the day's first hours again, so
the day does not end with everything switched off.

## Putting a schedule into an interval

`apply_schedule(inputs, schedule)` reads the clock hour from `inputs.time` and changes only units the schedule
decided:

- A unit the schedule has on that is off in the tables becomes dispatchable between its `low` and `high`, starts from
  0 MW with all of that range in reach, and offers at the step prices the schedule used.
- A unit the schedule has off that is on in the tables is held at 0 MW.
- A unit that is `fixed` or not `available`, and a unit where the schedule and the tables agree, is left as it is.

The schedule is hourly and the intervals are not. A unit is switched at the top of the hour.

## With intervals further apart

A long study does not need every interval. `sparse=True` clears the `times` you give as a chain in which each interval
stands for the time until the next:

```python
every_third = day.times[::3]                               # 15-minute steps on ERCOT
out = ercot.clear_day(day, shift_factors=sf, resource_nodes=nodes, times=every_third,
                      carry=('output', 'ramp', 'soc'), commit=True, sparse=True)
```

Without `sparse` a chain with gaps is wrong in two ways. A unit can move one interval of ramp per step, so one coming
back from zero climbs a third as fast as it could. And a battery is dispatched on one interval of energy while a whole
step is taken from its state of charge afterwards, so a nearly empty battery delivers up to three times what it holds.
[clearing_math.md](clearing_math.md#a-sequence-of-intervals) has the two corrections.

## What it does not do

- **Only the line limits you give it.** With no `network` the schedule balances the whole system as one. With it, the
  schedule holds the limits that were in force on the day, measured from the day's own flows. A line that was not
  limiting on the day is not in the table, so a schedule far from the day can overload a line it does not see. Wind
  and solar are left where they were on the day.
- **One run stands for the hour.** ERCOT's extras come from the run in the middle of each clock hour: its line limits,
  flows and battery offers. Limits that came and went inside the hour are missed.
- **No forecast error.** The schedule sees the day's demand, wind and solar exactly.
- **One battery fleet.** Batteries are planned as one, with one efficiency and, on the network, one place (the average
  of their shift factors, weighted by power). Clearing the intervals uses each battery's
  own offers and state of charge, which can leave less energy at a given hour than the schedule counted on.
- **Starts are instant.** A unit is at its minimum or above in the first interval of the hour it is switched on. There
  is no start-up or shut-down path.
- **It is a least-cost plan, not a record.** Real fleets are committed by their owners, on their own forecasts and
  contracts. See the accuracy below before reading a schedule as what would have happened.

## How close it is to what units did

The numbers in this section were measured before the schedule could take battery offers and line limits, so they
describe `commit=dict(storage=False, network=False)`. They have not been measured again with the two tables.

Measured on 58 ERCOT days from December 2025 to September 2026 (31 of them in August 2026), with the adapter's
defaults: the assumed minimum hours by technology and no must-run units. A unit-hour counts when the schedule decided
it, so units that were out or kept as on the day are left out.

| | All 58 days | Lowest day | Highest day |
|---|---|---|---|
| Unit-hours with the same on/off as the unit really had | 83.4% | 75.0% | 89.1% |
| The same, weighted by each unit's maximum output | 88.5% | 73.8% | 94.7% |

The schedule commits less than owners did. On average it has 39.5 GW of the units it decides on, against 42.7 GW in
reality. Coal and lignite account for 1.4 GW of the difference (8.6 GW against 10.0 GW). The gap is widest in winter
and spring, when demand is low: 6 GW in February and March, against 2 to 3 GW from July to September. In August the
schedule is right on 83.9% of unit-hours and 90.8% of MW.

Two reasons are known. A least-cost plan with exact knowledge of the day carries no margin for a forecast that turns
out wrong, and owners do. And the schedule has no network, so it does not keep a unit on for a local constraint.

No shortage is planned on any of the 58 days. The slowest day solves in 51 seconds, a typical one in under 10.
