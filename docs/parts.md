# Parts: what a clearing is built from, and adding your own

A clearing is one program. It is built from parts. Each part adds its variables and rows to the program, the program
is solved once, and each part reads its own answers back.

```python
import opensced

case = opensced.examples.three_bus()
opensced.clear(case)                                    # the default parts
opensced.clear(case, parts=opensced.default_parts())    # the same thing, written out
```

## The default parts

In the order they build the program:

| Part | What it adds | Code |
|---|---|---|
| `balance` | Energy offer blocks and the power balance. Always first. | `core/features/balance.py` |
| `reserves` | Reserve awards, and the room each resource's limits and ramp leave for them. | `core/features/reserves.py` |
| `storage` | Battery state of charge under energy and reserve awards. Needs `reserves`. | `core/features/storage.py` |
| `reserve_market` | Reserve offers, the reserve demand curves, limits on groups of products. Needs `reserves`. | `core/features/reserves.py` |
| `network` | Transmission constraints and node prices. | `core/features/network.py` |

A part is used in an interval only when it has something to do. `reserves` is left out when the rulebook has no
products or the interval has no reserve demand, `network` when there are no constraints, and each is left out when the
rulebook's `features` does not name it. A part that needs one that was left out is left out with it.

Mitigation is not a part: it is two clearings, the second with changed offers (`rules.two_step`). Your parts are used
in both.

## Changing the list

```python
parts = opensced.default_parts()

opensced.clear(case, parts=[p for p in parts if p.name != 'network'])     # leave one out
opensced.clear(case, parts=[*parts, MyPart()])                            # add one of your own
```

`clear`, `clear_sequence`, `market.clear` and `market.clear_day` all take `parts`.

The list is checked before anything is solved: the first part must be `balance`, no two parts share a name, and every
part comes after the parts it needs.

## Writing a part

A part is a class with a `name` and any of these methods. All are optional.

| Method | When | What it does |
|---|---|---|
| `active(inputs, rules)` | first | Return `False` to leave the part out of this interval. |
| `prepare(S, inputs, rules)` | before any variable | Read your tables into `S`. |
| `variables(P, S, inputs, rules)` | building | Add variables with `P.add(name, cost, upper)`. |
| `rows(P, S, inputs, rules)` | building | Add rows with `P.row(cols, vals, rhs)`. |
| `again(P, S, x, inputs, rules, passes)` | after each solve | Return `(lower, upper)` bounds to solve once more, or `None`. |
| `results(P, solution, S, inputs, rules)` | after the last solve | Return `{name: value}`. It lands in `result.extras`. |

What the methods are given:

- **`P`**, the program. `P.add(name, cost, upper)` adds a group of variables, each between 0 and its upper bound, and
  returns the index of the first. `P.start(name)` finds a group again. `P.row(cols, vals, rhs)` adds
  `sum(vals x variables[cols]) <= rhs` and returns the row's index. `P.in_balance(cols, vals)` puts variables into
  the power balance: `+1` for a MW that serves demand, `-1` for a MW that adds to it.
- **`S`**, what the parts share about the interval. `S['names']` are the resources and `S['at'][name]` a resource's
  index. `S['lo']` and `S['hi']` are how far each may move. `S['B']` is the table of energy blocks and
  `S['blocks_of'][i]` the variable indices of resource `i`'s blocks. A resource's output is `S['lo'][i]` plus the sum
  of its blocks. Parts before yours leave their own entries: `S['rv']` (who may carry each reserve product),
  `S['esr']` (which resources are batteries), `S['cons']` and `S['sf']` (constraints and their shift factors).
- **`inputs`**, the interval's `opensced.Inputs`. A table of your own goes in `inputs.notes`.
- **`rules`**, the rulebook. Settings of your own are simplest as arguments to your part.

Prices are duals. A row's price is `-solution.ineqlin.marginals[row]`, and a variable's value is `solution.x[index]`.

## An example: a limit on a group of resources

The resources named produce at most `max_mw` together. A MW over the limit costs `penalty`, so a limit nothing can
meet prices at the penalty instead of leaving the program without a solution.

```python
import numpy as np
import opensced


class GroupLimit(opensced.Part):
    name = 'group_limit'
    needs = ('balance',)

    def __init__(self, resources, max_mw, penalty=5000.0):
        self.resources, self.max_mw, self.penalty = list(resources), float(max_mw), float(penalty)

    def variables(self, P, S, inputs, rules):
        P.add('group_over', [self.penalty], [np.inf])

    def rows(self, P, S, inputs, rules):
        group = [S['at'][n] for n in self.resources if n in S['at']]
        blocks = [int(b) for i in group for b in S['blocks_of'].get(i, ())]
        floor = float(sum(S['lo'][i] for i in group))          # blocks are MW above each resource's floor
        S['group_row'] = P.row(blocks + [P.start('group_over')], [1.0] * len(blocks) + [-1.0], self.max_mw - floor)

    def results(self, P, solution, S, inputs, rules):
        return {'group_limit': {'price': float(-solution.ineqlin.marginals[S['group_row']]),
                                'over_mw': float(solution.x[P.start('group_over')])}}


case = opensced.examples.three_bus()
result = opensced.clear(case, parts=[*opensced.default_parts(), GroupLimit(['wind', 'gas'], max_mw=200)])
print(result)
print(result.extras['group_limit'])
```

Without the limit, wind and gas produce 250 MW between them. With it they are held to 200 MW, the peaker and the
battery make up the rest, and the system price goes from $54.75 to $90.00. The limit's own price is $42.75.

Keep what a part learns while building in `S`, as `S['group_row']` above, and not on the part itself: a clearing can
build its program more than once (once per pass of `rules.block_refine`, and twice under `rules.two_step`).

This part and a second one, `Import`, which uses `P.in_balance`, are in `opensced.examples`.

## What is not covered

- The ERCOT pricing run (`opensced.markets.ercot.pricing`) clears with the default parts.
- Unit commitment (`opensced.commit`) is a separate program and does not use parts.
