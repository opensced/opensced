# Changelog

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
