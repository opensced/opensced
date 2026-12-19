# Changelog

## 0.3.0

A clearing built from parts you can change, and commitment with the battery fleet's offers and the day's line limits.

- **Parts.** A clearing is now built from a list of parts, and the list can be changed. `clear`, `clear_sequence`,
  `market.clear` and `market.clear_day` take `parts=`: leave a default part out, or add one of your own to test a
  mechanism the engine does not have. New `opensced.Part` (the class to subclass) and `opensced.default_parts()`.
  What a part of your own returns is on the result as `result.extras`. `opensced.examples.GroupLimit` and
  `opensced.examples.Import` are two small parts to copy from, and `docs/parts.md` is the guide.
- Nothing changes for code that does not pass `parts`: the default list builds the same program, variable for
  variable and row for row, as before.
- Internal: the private `opensced.core.model._storage_state` moved to `opensced.core.features.storage.state`.
- `commit` takes two optional tables. `storage` is the battery fleet's offers by hour: it then sells and buys at the
  prices it asks, where before it discharged at $1/MWh. `network` is the hour's line limits and shift factors.
- ERCOT: `day.commitment_extras(shift_factors, resource_nodes)` builds both from the day's files, and
  `clear_day(..., commit=True)` passes them. **This changes the results of `commit=True`.** Without them a schedule
  could count on battery energy and on capacity behind full lines that the intervals did not deliver, and a chained
  day could run short. `commit=dict(storage=False, network=False)` gives the old schedule.
- `Schedule.hours` has `over_limit`, the MW planned over line limits.
- `commit`: `units` takes two optional columns, `hours_on_before` and `hours_off_before`. A plant still inside its
  minimum time on or off going into the day is held for the hours that remain. An hour the data takes a whole plant
  out (`available` False) no longer breaks a minimum time on, and a stop the data forces starts no minimum time off:
  the plant may come back as soon as it is available. **This can change a schedule on days with outages.**

## 0.2.0

Unit commitment, and chained runs that skip intervals.

- New `opensced.commit(units, system)`: a least-cost hourly on/off schedule for one day, from two plain tables. It is
  an optimisation only: start-up cost, minimum-energy cost, offer steps, minimum times on and off, combined-cycle
  configurations, reserve products, a battery fleet, wind and solar with curtailment, and load that buys below a bid.
  No unit is on or off because of what it did on other days. `help(opensced.commit)` has the tables.
- The schedule also requires that the highest demand net of wind and solar inside each hour can be covered
  (`within_hour`, on by default). Planned on hourly averages alone, a schedule switches units off on the hour in which
  the sun rises, before it has risen.
- New `opensced.apply_schedule(inputs, schedule)` puts a schedule's on/off into one interval in place of its own.
- `clear_day(day, commit=True)` does all of it for a day from `read_day`: builds the tables from the day's files,
  solves, applies. `commit=` also takes options for the tables, or a schedule you solved yourself. The schedule is on
  the result as `.schedule`.
- ERCOT: `day.commitment_tables()` builds the two tables from the 60-Day SCED Disclosure. ERCOT does not publish
  minimum times on and off; an assumed number of hours per technology is used, and `min_hours` replaces it for units
  you know. `must_run` names units that are on whenever available.
- New `sparse` option for `clear_sequence`, `carry_forward` and `clear_day`, for a chain that clears only some of a
  market's intervals (every third run, say). Ramp ranges and battery energy are then sized for the whole step.
  Before, a unit could move one interval of ramp per step and a battery was dispatched on one interval of energy while
  a whole step was taken from its state of charge. Off by default; nothing changes for intervals one interval apart.
- Without `commit` and `sparse`, results are the same as 0.1.1.

On 58 ERCOT days, with the adapter's assumed minimum hours, the schedule gives a unit the on/off it really had in
83.4% of the unit-hours it decides, 88.5% weighted by size. It commits about 3 GW less than owners did.
[docs/commitment.md](docs/commitment.md) has the tables, the program and what it leaves out.

## 0.1.1

Chaining a past day is much closer to the published prices, and `clear_day(day, carry=...)` gives different results
from 0.1.0 for a day read with `read_day`.

- New `anchor` option for `clear_day` and `clear_sequence`. With `anchor=('ramp', 'soc')`, ramp ranges and battery
  state of charge are carried as a difference from the day's own tables. Before, they were rebuilt from scratch at
  every interval and small errors added up over the day. A resource dispatched as its table says keeps its table's
  values, so only what the sequence does differently is carried.
- `clear_day` anchors whatever it carries when the day came from `read_day`, since that is a real past day. Pass
  `anchor=()` for the 0.1.0 behaviour. `clear_sequence`, and `clear_day` given a list of inputs, anchor nothing unless
  asked: the tables may be a forecast.
- New rulebook setting `limit_rounding`, 0.05 MW for ERCOT and 0 by default. ERCOT publishes HSL and LSL rounded to
  0.1 MW and HDL and LDL unrounded. An anchored ramp range treats an end within `limit_rounding` of a limit as sitting
  on it. Without this, on the two days measured, about a third of wind and solar units lost a fraction of a MW at
  every run and batteries made up the difference.
- Clearing without `carry` (a replay) is unchanged.

On 34 ERCOT days (9,937 runs), with our own shift factors, a chained day is within $1 of
ERCOT's system lambda on 96.8% of runs, against 98.4% when every run is cleared from ERCOT's own tables. The README
lists what is still open.

## 0.1.0

Initial release.
