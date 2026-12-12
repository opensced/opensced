# ERCOT

```python
import opensced
ercot = opensced.market('ercot')
day = ercot.read_day('my_data/2026-08-12')
print(day)                 # which files were found, how many runs
day.times                  # the SCED runs
```

## The files

`read_day(folder)` looks for one file per report, named after the report's endpoint on ERCOT's public API (which is
why some start `60_` and others `60d_`). Each may be `.parquet`, `.csv` or `.csv.gz`, holds one operating day, and
keeps ERCOT's own column names. `.parquet` needs pyarrow: `pip install "opensced[parquet]"`.

| File name | Report | ERCOT id | Used for |
|---|---|---|---|
| `60_sced_gen_res_data` | 60-Day SCED Disclosure, generation resources | NP3-965-ER | Required |
| `60d_sced_esr_data` | 60-Day SCED Disclosure, storage resources | NP3-965-ER | Required |
| `60d_sced_resource_as_offers` | 60-Day SCED Disclosure, reserve offers | NP3-965-ER | Reserve offers |
| `60_load_res_data_in_sced` | 60-Day SCED Disclosure, Load Resources | NP3-965-ER | Reserves from loads |
| `dam_sced_as_demand_curves` | Ancillary Service Demand Curves | NP4-212-CD | Reserve demand |
| `dam_as_plan` | DAM Ancillary Service Plan | NP4-33-CD | The hourly reserve requirements. Needed for the limit on Non-Spin from non-controllable loads |
| `shdw_prices_bnd_trns_const` | SCED Shadow Prices and Binding Transmission Constraints | NP6-86-CD | Constraints |
| `lmp_node_zone_hub` | LMPs by Resource Node, Load Zone and Hub | NP6-788-CD | Scoring |
| `sced_system_lambda` | SCED System Lambda | NP6-322-CD | Scoring |
| `rt_clear_price_cap_sced` | Real-Time Clearing Prices for Capacity by SCED Interval | NP6-332-CD | Scoring |

The demand curves are published per hour; every other report is per SCED run, about every five minutes. `print(day)`
lists each file as found (with its row count) or missing.

What a folder can do depends on what is in it:

| In the folder | You get |
|---|---|
| The two Required files | A cleared run, energy only. ERCOT clears energy and reserves together, so the price is approximate |
| Plus reserve offers, Load Resources, demand curves and the AS plan | Energy and reserves cleared together, as ERCOT does |
| Plus the constraints file and your shift factors | The network, and a price at every node |
| Plus the three Scoring files | The comparison with what ERCOT published |

## Getting the files

ERCOT posts the same reports in two places, and a replay needs both.

**The 60-day disclosure: ERCOT's website, no account.** The four disclosure files come in one zip per operating day
from the report's page, [NP3-965-ER](https://www.ercot.com/mp/data-products/data-product-details?id=NP3-965-ER)
(the list of files is at `https://www.ercot.com/misapp/GetReports.do?reportTypeId=13052`). Years of days are kept.

- The zip is named by the day it was posted, which is the operating day plus 60 days: operating day September 10,
  2026 is `...20261109...60_Day_SCED_Disclosure.zip`, and the files inside end in `-09-NOV-26.csv`. Check the
  `SCED Time Stamp` column once you open one.
- One zip is about 55 MB and 750 MB unzipped. It holds ten CSVs. Four are used:

| In the zip | Save it as |
|---|---|
| `60d_SCED_Gen_Resource_Data-<date>.csv` | `60_sced_gen_res_data.csv` |
| `60d_ESR_Data_in_SCED-<date>.csv` | `60d_sced_esr_data.csv` |
| `60d_SCED_Resource_AS_OFFERS-<date>.csv` | `60d_sced_resource_as_offers.csv` |
| `60d_Load_Resource_Data_in_SCED-<date>.csv` | `60_load_res_data_in_sced.csv` |

  The other six (self-arranged AS, SMNE, manual overrides, offer updates) are not read. Each CSV already holds exactly
  one operating day; rename it and leave its columns alone. Gzip it if you want the space back.

**Everything else: ERCOT's public API, free account.** The website keeps the other reports for a short time only:
5 days for node prices and system lambda, 7 days for shadow prices and reserve prices, 31 days for the demand curves
and the AS plan. By the time a day's disclosure is out, they are gone from the website. Two ways to have them:

- ERCOT's public API serves history. Register at [apiexplorer.ercot.com](https://apiexplorer.ercot.com) for a
  subscription key (free). Each report is one endpoint,
  `https://api.ercot.com/api/public-reports/<report id>/<file name>`, for example
  `.../np6-322-cd/sced_system_lambda`, filtered by date. Save each day's rows under the file name in the table above.
  The API also serves the four disclosure files, under the same names.
- Or save the website's files every few days, and wait 60 days for the disclosure. The website posts these reports
  as one small file per SCED run, which you would join into one file per day.

The four disclosure files are read in both of ERCOT's column styles: the website's ("Base Point",
"AS Capability REGUP", "State of Charge") and the API's ("basePoint", "ASCapREGUP", "SOC"). The other reports are read
in the API's column names. Where the two differ, the website's disclosure files carry more decimals: the API rounds
some MW values (reserve offer blocks, Load Resource capability) to one decimal place.

For a first run, the warning about `as_deployments` can be ignored; "What is simplified" below explains it.

If you already hold the tables as DataFrames, skip the folder:

```python
inputs = ercot.inputs(sced, when='2026-08-12 17:00:27', reserve_offers=offers, load_resources=loads,
                      reserve_demand=curves, constraints=binding, shift_factors=sf, resource_nodes=nodes)
```

## Your two inputs

**`shift_factors`**: a DataFrame, one row per constraint, one column per settlement point. The row labels must match
the ids this adapter gives constraints:

```text
<constraintName>|<fromStation>|<toStation>|<contingencyName>
```

`ercot.adapter.constraint_name(table)` builds them from the published report. ERCOT posts its own shift factors
only to its secure Market Information System; see [data_flow.md](data_flow.md#shift-factors). A constraint with no row in your table
is left out of the clearing; `inputs.notes['constraints_without_shift_factors']` lists which.

**`resource_nodes`**: resource name to settlement point, as a dict, a Series, or a DataFrame with columns `resource`
and `node` (and `share` for a resource split over several points). `opensced.unmapped(inputs)` lists resources with
no node.

## How a SCED run becomes the input tables

| Table | From |
|---|---|
| `resources.dispatchable` | Telemetered status is one SCED can move: ON, ONRUC, ONOPTOUT, ONEMR, ONOS (on an Output Schedule) and OFFQS (off-line quick start). Everything else is held at its base point |
| `resources.low`, `high` | LSL and HSL |
| `resources.ramp_low`, `ramp_high` | LDL and HDL |
| `resources.output` | Base point |
| `energy_offers` | The SCED2 curve, the one SCED dispatched on after mitigation. No curve: ERCOT's proxy offer |
| `storage` | SOC, minSOC, maxSOC |
| `reserve_limits` | Disclosed capability x the rulebook's minutes of ramp, per product. RRS is three products: `RRS-PFR`, `RRS-FFR`, `RRS-UFR` |
| `reserve_offers` | On-line resources through ONRES and REGDN blocks, off-line ones through OFFNS. Block 6 of each row is ERCOT's proxy offer for unoffered capacity. An off-line unit may carry Non-Spin only, a quick-start unit ECRS and Non-Spin, a synchronous condenser RRS and ECRS |
| Load Resources, non-controllable | Carry reserves only, up to the consumption they can drop. Their self-arranged MW are offered at $0 |
| Load Resources, controllable | Dispatched as negative output between -HDL and -LDL on their bid-to-buy curve, and carry reserves. Held at their base point when offline or without a bid curve |
| `reserve_demand` | The hour's demand curves, from the latest posting made before the run |
| `demand` | The sum of the run's base points, less what controllable loads consume (they are resources, not demand) |
| `constraints` | Every constraint ERCOT reported for the run: reported flow, limit and maximum shadow price |

Extra columns `type` (ERCOT's resource type, such as `PVGR` or `WIND`; `NCLR` and `CLR` for Load Resources) and
`status` ride along on `resources` for filtering.

## A day as one chain

```python
out = ercot.clear_day(day, shift_factors=sf, resource_nodes=nodes, carry=('output', 'ramp', 'soc'))
```

Without `carry`, every run starts from ERCOT's own telemetry for that run: a replay. With it, a run starts from the
engine's dispatch in the run before. Everything else (offers, limits, demand, constraints) is still read per run.

A day from `read_day` has its telemetry, so `clear_day` anchors what it carries on such a day unless told otherwise:
the call above is the same as passing `anchor=('ramp', 'soc')`.

With `anchor=()` nothing is anchored, which is how 0.1.0 chained a day: dispatch ranges are rebuilt from the
disclosure's ramp rates (`ramp_up`, `ramp_down`) by ERCOT's formula in 6.5.7.2, and state of charge is moved by what
each battery was dispatched. This is the mode a forecast needs, because tomorrow's telemetry does not exist yet, and
it drifts from ERCOT's record over a day.

- `'soc'`: a battery's state of charge is the one ERCOT reported for the run, moved by the energy the chain has
  dispatched differently from ERCOT's base points so far. ERCOT's reported charge already holds each battery's real
  efficiency and anything else the files do not say.
- `'ramp'`: a resource's HDL and LDL are the ones in the run's file, moved by how far the chain's dispatch in the run
  before was from ERCOT's base point. An end that sits on HSL or LSL is not moved away from it.

The SCED disclosure writes HSL and LSL to 0.1 MW while HDL and LDL carry more decimals, so an HDL can sit a few
hundredths of a MW above the HSL it was cut at. The rulebook's `limit_rounding` (0.05 MW) tells the chain to treat
such an end as sitting on the limit. Without it, on the two days measured, about a third of wind and solar units lost a
fraction of a MW at every run, 8 to 10 MW in all, and batteries made up the difference all day.

A chained what-if on a past day (a unit out, more demand) uses the same call with edited inputs: what the edit changes
in dispatch is what gets carried.

## Deciding which units are on

```python
out = ercot.clear_day(day, shift_factors=sf, resource_nodes=nodes, carry=('output', 'ramp', 'soc'), commit=True)
units, system = day.commitment_tables()          # what commit=True builds from the day's files
```

[commitment.md](commitment.md) describes the schedule. This is how an ERCOT day becomes its two tables. Everything is
read from the 60-Day SCED Disclosure of that day.

Thermal units are the resource types CCGT90, CCLE90, SCGT90, SCLE90, GSREH, GSNONR, GSSUP, CLLIG, NUC, DSL and RENEW.
Per unit and clock hour:

- **Limits**: the hour's median LSL and HSL. An hour with no HSL takes the unit's median HSL while on that day. A
  missing or impossible LSL takes the unit's usual share of HSL that day, else its technology's.
- **Prices**: the SCED1 curve, which is the offer before mitigation (the three-part offer curve if there is none), read
  at the middle of four equal steps between LSL and HSL and never falling from one step to the next. `min_cost` is the
  minimum-energy offer.
- **Start cost**: the hot start-up offer for a unit that is on at the start of the day, the intermediate one
  otherwise. A unit with none takes its technology's median $ per MW that day.
- **Kept as on the day** (`fixed`): a unit on an Output Schedule (ONOS) for most of the hour, nuclear units, and a unit
  with no HSL. **Out** (`available` False): OUT, NA, EMR or EMRSWGR for most of the hour.
- **Reserves**: Reg-Up is 5 minutes of ramp, ECRS 10, Non-Spin 30, RRS 20% of HSL, each inside HSL less LSL. A unit that
  telemetered OFFQS in the hour can give its HSL as Non-Spin while off.
- **Plants**: a combined cycle's configurations (`..._CC1_1`, `..._CC1_2`) are one plant.

For the system, per hour: demand is the hour's highest total output, less hydro and anything else that is not thermal,
wind, solar or storage, which is kept as on the day. Wind and solar are their HSL. The battery fleet is the sum of the
storage resources that are on. Each product's need is what thermal units and batteries carried.

**Minimum times are assumed.** ERCOT does not publish how long a unit must stay on or off. The adapter uses one number
of hours per technology for both: 24 for coal and lignite, 8 for gas steam and RENEW, 4 for combined cycles, 1 for
combustion turbines and diesel (`commitment.MIN_HOURS`). Replace it for the units you know, and name units that run
whenever they are available (a plant that also supplies steam, say):

```python
ercot.clear_day(day, ..., commit={'min_hours': {'MY_UNIT_1': 12}, 'must_run': ['MY_STEAM_HOST_1']})
```

When a schedule is applied, only a unit whose status is OFF is switched on, and only a unit in an on-line status SCED
dispatches (ON, ONREG, ONRUC, ONHOLD, ONOPTOUT) is switched off. A unit switched on offers at the SCED1 prices the
schedule used, not at a mitigated curve.

## Offer mitigation: one step or two

ERCOT clears in two steps (Protocols 6.5.7.3(14)). Step 1 enforces only the competitive constraints and gives each
resource a reference price. Step 2 enforces everything, after raising every offer to a floor and capping the offers
of resources that failed the competitiveness test.

```python
inputs = day.inputs(run)                    # ERCOT's step-2 curves, already mitigated: the clearing runs once
inputs = day.inputs(run, curve='SCED1',     # the curves before mitigation: the clearing runs both steps
                    mitigated=names, mitigated_offer_caps=caps, categories={'SOME_COGEN_CC1': 'qf'})
result = ercot.clear(inputs)
result.reference_prices                     # step-1 price at each resource
result.step1                                # the step-1 clearing
```

| Input | Where it comes from |
|---|---|
| Curves before mitigation | The SCED1 columns of the disclosure |
| Which constraints are competitive | The `CCTStatus` column of the constraints report |
| Floor by category | The rulebook. The category comes from the resource type; a Qualifying Facility is not marked in the files, so pass `categories` for those |
| Which resources are capped | `mitigated`. ERCOT's competitiveness test is not run here |
| Their caps | `mitigated_offer_caps`. `ercot.helpers.generic_offer_caps(resources, fuel_index_price, rules)` gives ERCOT's generic cap, 10.5 or 14.5 times the gas index price. Cost-based caps above that are confidential |

Checked on all 288 runs of August 12, 2026 against ERCOT's own step-2 curves, with each unit's category and the set
of capped units read from ERCOT's result: floors match within a cent on 99.2% of the 16,101 curve segments ERCOT
raised, and 99.99% of the 701,306 segments ERCOT left alone are left alone. Caps match within a cent on 21% of the
2,990 capped segments and within $1 on 44%: those at the generic cap match exactly, those at the reference price are
within about $0.20, and those set by confidential costs cannot be reproduced.

## What is simplified

- **Demand** is what SCED dispatched, not ERCOT's own demand target, which is not published.
- **Controllable loads have no node.** Unless your `resource_nodes` names them, they do not affect any constraint.
  `ercot.inputs(..., controllable_loads=False)` treats them as fixed demand instead.
  A controllable load is awarded each reserve product only up to the MW it is qualified for. ERCOT does not publish
  that number. `helpers.qualified_mw(load_resource_rows)` reads a lower bound off ERCOT's own awards. `read_day` does
  that on the day's own files and applies it; `ercot.inputs(..., qualified_mw=...)` takes your own table (many days
  give a better bound than one). March 23, 2026 19:15 goes from -$1.41 to -$0.36 with it.
- **Starting units and Non-Spin deployments.** A unit in STARTUP carries no reserve, with two exceptions the
  protocols name (6.4.9.1.1(4)-(5)): a quick-start unit, and a unit that was carrying off-line Non-Spin and starts while
  ERCOT has Non-Spin deployed. Those keep Non-Spin on their on-line offer, up to HSL less base point. When Non-Spin was
  deployed is not in any data report. ERCOT's Control Room posts it as operations messages
  (ercot.com/services/comm/mkt_notices/opsmessages: "CM-ASM-NOTF AS_TYPE: Non-Spin ... DEPLOYED" and "All Non-Spin has
  been recalled"), and the site keeps only six months. Give the day a file `as_deployments` with columns `product`,
  `start`, `end` (one row per span, `product` = `NonSpin`). Without it only quick-start units keep Non-Spin while
  starting, and `read_day` warns if the day has a unit that would have needed it. The times cannot be inferred from
  the SCED files: units that were carrying off-line Non-Spin start together all day long (300 runs on 31 days with
  two or more doing so, 23 of them inside a deployment).
- **Use ERCOT's posted files when the API disagrees.** The API's copy of a report can be incomplete or uncorrected:
  it serves no reserve offers for June 4, 2026 after 17:35 (ERCOT's daily zip has all 24 hours), and it still serves
  the zero-filled offers of December 2025 and January 2026. The adapter reads the posted CSV as it is, in both
  spellings of its columns (`PRICE1_NS` in files posted to April 2026, `PRICE1_NSPIN` later). Check that every SCED
  run of a day has reserve offer rows before trusting it.
- **A blank status.** ERCOT's file leaves a unit's status blank (printed `NA`) in about a third of all runs, usually
  for one run while the unit changes state. `read_day` gives such a unit the last status it had
  (`day.blank_status = 'previous'`); `'none'` holds it at its base point with no reserves instead. Measured on the 6,166
  runs of 33 days that have such a unit: `'previous'` moves the system price by more than $0.05 in 15 of them, each
  time toward ERCOT's, e.g. four quick-start hydro units that keep their ECRS in the run they come on (January 28,
  2026 07:00, $6.18 -> $0.00).
- **Off-line units on ERCOT's proxy offer.** An off-line unit is awarded only the Non-Spin its QSE offered on an
  off-line offer, unless it is quick-start. A few other units are also awarded through ERCOT's proxy offer for
  unoffered capacity (nine units on 22 days; 78 others in the same position never were). Which units is not published.
  `helpers.offline_proxy_units()` reads them off ERCOT's awards and `read_day` applies it to the day's own files;
  pass `offline_proxy=[...]` to name them yourself, or `[]` for none.
- **The constraint list is ERCOT's.** The engine is told which constraints were active. It does not find them from a
  full network model.
- **Before February 3, 2026** ERCOT's daily reserve offer files wrote unpriced cells as 0, so a real $0 offer and a
  blank look the same (Market Notice M-B040326-01). **Use ERCOT's corrected files.** They were posted once, on April 10,
  2026, as `60d_SCED_Resource_AS_OFFERS_02032026_thru_04032026_SUPPLEMENTAL` on the NP3-965-ER report page (1 GB, one
  CSV per operating day from December 5, 2025 to February 2, 2026); the API and the daily zips still serve the
  zero-filled ones. Save the day's corrected CSV as `60d_sced_resource_as_offers` and the adapter sees its blank prices
  and reads every 0 as a real offer. On January 25, 2026 that takes the worst system price error from $1.52 to $0.12.

  With only the zero-filled file, about one zero cell in eleven is a real offer. The adapter then reads a 0 as "not
  offered" and puts the real ones back from two more files, if you give them:
  - `2day_agg_sced_as_offers` (NP3-906-EX) is the exact sum of every resource's offers, so its MW at $0 is the total to
    restore for each product.
  - `reference_sced_resource_as_offers` is the reserve offer disclosure of any day on or after February 3, 2026. It
    says which resources offer which product at $0. With it the restored MW go to the right resources for about
    four fifths of the total (measured on later days with their blanks hidden). Without it only the total is right.

  `inputs.notes['zero_offers_restored']` shows, per product, how much was placed on which evidence.
- **December 2025** files have two more gaps. The reserve offer disclosure has an empty `offerType` column; the
  adapter reads the type from the proxy block instead (no row wrong on three later days that have the column). Early
  downloads of the generation file lack `ASCapRRSPFR` and `ASCapRRSFFR`; the adapter stops with an error, and ERCOT's
  API has them.
- **Demand curves must be ERCOT's, every point.** A curve cut down to a hundred points keeps its total MW but moves
  prices along it by tens of dollars. A file that lacks a product for the run's hour is an error.
