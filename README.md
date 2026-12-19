# opensced

An open market-clearing engine for power markets. Give it offers, limits, reserve demand and network constraints for
one dispatch interval, and it returns the system price, the price at every node, dispatch, reserve awards and reserve
prices.

The first market is **ERCOT's real-time market**: SCED with energy and ancillary services co-optimized, live since
December 5, 2025. The engine implements ERCOT's clearing rules as a dated rulebook and reads ERCOT's public report
formats. [docs/clearing_math.md](https://github.com/opensced/opensced/blob/main/docs/clearing_math.md) writes out the program it solves.

**This repository is the engine only. It ships no market data.** You bring the inputs.

A hosted version is coming. Join the waitlist at [opensced.io](https://opensced.io).

## Install

```bash
pip install opensced
```

Python 3.10 or later. It depends on numpy, pandas and scipy only. The examples and tests are in the
[repository](https://github.com/opensced/opensced).

**On an older version? Upgrade with `pip install --upgrade opensced`.** Version 0.3.0 lets you change the parts a
clearing is built from and add your own (`clear(inputs, rules, parts=[...])`). It changes no result unless you pass
`parts` or use `commit=True`, whose schedule now uses the battery fleet's offers and the day's line limits. Version
0.2.0 added unit commitment (`clear_day(day, commit=True)`). Version 0.1.1 changed the results of a
chained day (`clear_day` with `carry`), which follow the published prices much more closely than in 0.1.0. See the [changelog](https://github.com/opensced/opensced/blob/main/CHANGELOG.md).

## Five minutes, no data

```python
import opensced

case = opensced.examples.three_bus()     # a made-up grid: 3 nodes, 3 generators, a battery, one line
result = opensced.clear(case)
print(result)
```

```text
Clearing  [rules: custom]
  system lambda     $54.75 /MWh
  dispatched        250.0 MW across 2 resources
  constraints       1 of 1 binding; highest $82.92 on WEST-CITY
  node prices       $5.00 to $54.75 over 3 nodes
```

```python
result.node_prices()      # WEST 5.00, NORTH 38.17, CITY 54.75
result.dispatch           # MW per resource
result.shadow_prices      # $/MWh per constraint
```

Everything is a pandas object. Change an input and clear again:

```python
opensced.clear(case.copy(demand=300)).system_lambda
```

## The clearing

One interval is one linear program, solved with HiGHS through scipy:

```text
minimize    energy offer cost + reserve offer cost - value of reserves bought on the demand curves
          + shortage price x shortfall - surplus price x surplus + max shadow price x constraint violations

subject to  power balance       sum of dispatch + shortfall - surplus = demand
            dispatch range      each resource between its limits and what its ramp rate can reach
            network             flow + sum(shift factor x change in output) <= limit + violation
            reserves            energy and awards share each resource's headroom; offers; demand curves; limits
            storage             energy and reserve awards fit in each battery's state of charge
```

Prices are the program's duals:

| Price | Is |
|---|---|
| System lambda | Dual of the power balance |
| Shadow price of a constraint | Dual of its row |
| Node price | `lambda - sum(shift factor x shadow price)` |
| Reserve clearing price | Dual of the product's demand row |

- **Energy.** An offer curve is a sloped line between its points. It is cut into steps and the program is solved
  again with finer steps around each resource's dispatch, so dispatch lands where the line meets the price.
- **Network.** Only the change in dispatch is multiplied by shift factors; the flow at current outputs is an input.
  A constraint nothing can relieve prices at its maximum shadow price.
- **Reserves.** Cleared in the same program as energy. Several products can serve one demand curve.
- **Storage.** Each product has a duration; a battery's awards must fit in the energy it holds.
- **Mitigation.** Optionally two steps: reference prices from the competitive constraints, then floors and caps.

The full formulation is in [docs/clearing_math.md](https://github.com/opensced/opensced/blob/main/docs/clearing_math.md). The code for each part is one short file
in `src/opensced/core/features/`.

The parts are a list you can change. Leave one out, or add a mechanism of your own and clear real days with it:

```python
result = opensced.clear(inputs, rules, parts=[*opensced.default_parts(), MyPart()])
```

[docs/parts.md](https://github.com/opensced/opensced/blob/main/docs/parts.md) shows how to write one, with a worked example.

## A real ERCOT run

```python
ercot = opensced.market('ercot')
day = ercot.read_day('my_data/2026-08-12')                # your folder of ERCOT's public files for one day
print(day)                                                # which files were found, how many SCED runs
run = day.times[0]

result = ercot.clear(day.inputs(run))                     # no network: one price for the whole system
result.system_lambda, day.published_lambda()[run]         # the engine's price, and ERCOT's

inputs = day.inputs(run, shift_factors=my_shift_factors, resource_nodes=my_resource_nodes)    # with your network
result = ercot.clear(inputs)                              # uses the rulebook in force that day
opensced.score(result, system_lambda=day.published_lambda()[run], node_prices=day.published_node_prices().loc[run])
```

[docs/ercot.md](https://github.com/opensced/opensced/blob/main/docs/ercot.md#getting-the-files) says where to download each file and what to name it.

A whole day:

```python
out = ercot.clear_day(day, shift_factors=my_shift_factors, resource_nodes=my_resource_nodes)
out.system_lambda      # time -> $/MWh
out.node_prices        # time x settlement point
opensced.score(out, system_lambda=day.published_lambda(), node_prices=day.published_node_prices())
```

A run of intervals, each starting where the last one ended:

```python
out = ercot.clear_day(day, shift_factors=sf, resource_nodes=nodes, carry=('output', 'ramp', 'soc'))
out = opensced.clear_sequence(list_of_inputs, rules)       # any market, any list of intervals
```

`carry` picks what the engine works out from the interval before instead of reading from each interval's tables:
each resource's starting output, how far its ramp rate lets it move, and each battery's state of charge.

A day read from a market's files is a past day: its tables already hold what really happened. `clear_day` uses that
by default. A carried ramp range or state of charge is the one in the interval's own table, moved by what the run did
differently so far. A resource dispatched as its table says keeps its table's values, so only a difference in dispatch
is carried. This is the `anchor` option:

```python
ercot.clear_day(day, ..., carry=('output', 'ramp', 'soc'))                          # anchored: day came from read_day()
ercot.clear_day(day, ..., carry=('output', 'ramp', 'soc'), anchor=())               # rebuilt from scratch at every step
opensced.clear_sequence(list_of_inputs, rules, anchor=('ramp', 'soc'))              # off unless asked for
```

`clear_sequence`, and `clear_day` given a list of inputs, do not anchor unless asked, because the tables may be a
forecast and a forecast has no real outcome to anchor on. Rebuilt from scratch, small errors add up over the day.

On 34 ERCOT days (9,937 runs), with our own shift factors, a chained day is within $1
of ERCOT's system lambda on 96.8% of runs. Clearing every run from ERCOT's own tables gives 98.4% with the same
shift factors. On each day's 24 highest-priced runs the average difference is $0.80 chained and $0.31 unchained.
Your numbers depend on the shift factors you supply. What is still open:

- Most of the gap is on high-price days. On three of the 34 days the chained run misses 30 or more runs that the
  unchained one has within $1.
- The largest differences come from battery state of charge at evening peaks. When most batteries are nearly empty,
  a shortfall of a few MWh in a handful of them moves the price by tens of dollars.
- A chained what-if on a past day has not been checked against a real event.

Deciding which units are on, instead of taking it from the day's files:

```python
out = ercot.clear_day(day, shift_factors=sf, resource_nodes=nodes, carry=('output', 'ramp', 'soc'), commit=True)
out.schedule.on                                            # unit x hour: the least-cost on/off for the day

units, system = day.commitment_tables()                    # the same in steps: the day as two tables,
schedule = opensced.commit(units, system)                  # the schedule (edit the tables first for a what-if),
out = ercot.clear_day(day, ..., commit=schedule)           # and the day cleared with it
```

`commit` is an optimisation over the day: start-up and minimum-energy cost, offer steps, minimum times on and off,
combined-cycle configurations, reserves, batteries, wind and solar. No unit is on or off because of what it did on
other days. [docs/commitment.md](https://github.com/opensced/opensced/blob/main/docs/commitment.md) has the tables,
what the schedule holds and what it leaves out.

A long study does not need every interval. `times=day.times[::3], sparse=True` clears every third run as a chain in
which each interval stands for the time until the next: ramp ranges and battery energy are sized for the whole step.

Run the examples:

```bash
python examples/01_three_bus.py                          # the made-up grid, step by step: no data needed
python examples/02_ercot_one_run.py my_data/2026-08-12   # one real SCED run against ERCOT's published prices
python examples/03_what_if.py my_data/2026-08-12         # more demand, less solar, a changed rule
```

## How data feeds the engine

```mermaid
flowchart LR
  A["ERCOT public reports<br/>(you download)"] --> R["ercot.read_day<br/>adapter"]
  B["shift_factors, resource_nodes<br/>(you supply)"] --> R
  R --> I["Input tables<br/>one set per SCED run"]
  RB["Rulebook<br/>in force on the date"] --> C
  I --> C["opensced.clear<br/>one linear program"]
  C --> O["Prices, dispatch,<br/>reserve awards"]
  O --> S["opensced.score<br/>against ERCOT's prices"]
```

The full chart, with every ERCOT report and the table it fills, is in [docs/data_flow.md](https://github.com/opensced/opensced/blob/main/docs/data_flow.md). The
input tables are defined column by column in [docs/schema.md](https://github.com/opensced/opensced/blob/main/docs/schema.md).

## What you bring

A folder with one operating day of ERCOT's public reports ([docs/ercot.md](https://github.com/opensced/opensced/blob/main/docs/ercot.md#getting-the-files) says where
to get each file). ERCOT
publishes everything the clearing needs except two things:

| Input | What it is |
|---|---|
| `shift_factors` | A table, constraint x settlement point: MW of flow on the constraint per MW injected there |
| `resource_nodes` | Which settlement point each resource injects at |

This package does not ship either, and does not estimate them. Without them a run still clears, as one node with no
network. ERCOT posts its shift factors to its secure Market Information System
([docs/data_flow.md](https://github.com/opensced/opensced/blob/main/docs/data_flow.md#shift-factors)). To forecast instead of replay, you replace any other table
with your own: demand, offers, wind and solar limits, outages.

## The inputs

One interval is an `opensced.Inputs`: a handful of plain tables. `resources` and `demand` are required, the rest are
optional and switch features on.

| Table | One row per | Switches on |
|---|---|---|
| `resources` | Resource: limits, ramp range, current output | |
| `energy_offers` | Offer curve point | |
| `demand` | One number, MW | |
| `constraints`, `shift_factors`, `resource_nodes` | Constraint; constraint x node; resource | The network and node prices |
| `reserve_demand`, `reserve_limits`, `reserve_offers` | Demand curve point; resource and product; offer block | Reserves cleared with energy |
| `storage` | Battery: state of charge and its bounds | State-of-charge limits on reserves |

```python
print(opensced.schema())              # every table, column by column, with units
print(opensced.schema('resources'))   # one table
inputs.validate()                     # raises with the table and the row at fault
```

The full data dictionary is in [docs/schema.md](https://github.com/opensced/opensced/blob/main/docs/schema.md). ERCOT's own calculations (dispatch limits from
ramp rates, proxy offers, constraint caps) are in `opensced.market('ercot').helpers`, for when you forecast the
underlying numbers instead of reading ERCOT's result.

## Markets and rule versions

A market is its public-file adapter plus a list of dated rulebooks. A rulebook holds the numbers and switches the
clearing used from one date until the next change: penalty prices, reserve products and their durations. ERCOT has
two so far: go-live on December 5, 2025, and January 1, 2026, when the RRS kept for primary frequency response rose
from 1,365 MW to 1,377 MW.

```python
ercot.rules.versions()                     # every rulebook, with its start date and source
rules = ercot.rules.on('2026-08-12')       # the one in force that day
print(rules)

# Test a rule change before it exists
draft = rules.replace(name='draft/ecrs-2h', products={'ECRS': {'duration_hours': 2.0}})
rules.diff(draft)
ercot.clear(inputs, rules=draft)
```

Clearing a date picks its rulebook automatically, so a backtest across a rule change uses the right rules on each
side. More in [docs/rules.md](https://github.com/opensced/opensced/blob/main/docs/rules.md) and [docs/ercot.md](https://github.com/opensced/opensced/blob/main/docs/ercot.md).

`opensced.list_markets()` shows what is built. Today that is ERCOT. PJM, MISO, SPP, CAISO and NYISO are planned in
the same package, on the same input tables.

## What it does not do

- It does not estimate shift factors or map resources to nodes.
- It does not forecast anything. It clears the inputs it is given.
- Clearing an interval does not decide which units are online: that is an input, through each resource's limits.
  `commit` decides it for a day, as a least-cost plan with no forecast error, inside the line limits it is given. It is not a record of
  what owners would have done.
- A chained run assumes every resource does exactly what it was told. Real fleets drift from their instructions.
  On a day read from files, only what the run did differently from the day's own tables is carried.
- For ERCOT, demand is the sum of ERCOT's base points rather than ERCOT's own demand target, which is not published.
  [docs/ercot_conformance.md](https://github.com/opensced/opensced/blob/main/docs/ercot_conformance.md) lists what is still open.
- Dates before December 5, 2025 cleared under different rules (energy only, with a scarcity adder) and are not
  modelled yet.

## Checked against ERCOT

The clearing was checked against ERCOT's published system lambda on every SCED run of 34 operating days from December
11, 2025 to September 15, 2026, with congestion taken from ERCOT's own published node prices so that only the
clearing rules and math are tested. Of 9,909 runs, 9,904 are within $1 of ERCOT. The five that are not:

| Run | Difference | Cause |
|---|---|---|
| December 11, 2025 16:35 | -$20.93 | ERCOT held batteries at zero energy in this one run. Not a rule that can be read from the files |
| March 23, 2026 21:30 | +$7.91 | Depends on when ERCOT had Non-Spin deployed, which is not in any data report |
| June 4, 2026 14:07 | -$1.15 | A run between the five-minute runs. Not yet examined |
| August 26, 2026 22:30 | +$1.13 | How a battery short on stored energy splits RRS and ECRS. Rule not identified |
| January 28, 2026 07:20 | -$1.00 | Not yet explained |

[docs/ercot_conformance.md](https://github.com/opensced/opensced/blob/main/docs/ercot_conformance.md) lists every clearing rule in ERCOT's Protocols against what the
engine does. Node prices also depend on the shift factors you supply, which are not part of the engine.

Three inputs the clearing needs are not in ERCOT's data reports, and are read off ERCOT's own results for the day
unless you supply them: when Non-Spin was deployed, the qualified MW of controllable loads, and which off-line units
ERCOT awards through its proxy offer. [docs/ercot.md](https://github.com/opensced/opensced/blob/main/docs/ercot.md) covers each.

## Questions and bugs

Open an issue on GitHub: https://github.com/opensced/opensced/issues

## Licence

Apache-2.0. See [LICENSE](https://github.com/opensced/opensced/blob/main/LICENSE).
