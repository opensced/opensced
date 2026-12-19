"""A market: its rulebooks and the adapter that turns its public files into input tables."""
import pandas as pd

from opensced.core.model import clear
from opensced.core.result import DayResult


class Market:
    """Get one with opensced.market('ercot').

    rules                    the market's rulebooks: .on(date), .get(name), .versions()
    inputs(...)              build one interval's Inputs from the market's published tables
    read_day(folder)         load a folder of downloaded files for one operating day
    clear(inputs)            clear one interval under the rulebook in force at inputs.time
    clear_day(day, ...)      clear every interval of a day"""

    def __init__(self, name, title, rulebooks, adapter, interval_minutes):
        self.name, self.title, self.rules, self.adapter, self.interval_minutes = name, title, rulebooks, adapter, interval_minutes
        self.__doc__ = f'{title}\n\n{adapter.__doc__ or ""}'

    def rules_for(self, when=None, rules=None):
        if rules is not None:
            return rules
        return self.rules.latest if when is None else self.rules.on(when)

    def inputs(self, *args, **kw):
        return self.adapter.inputs(*args, **kw)

    def read_day(self, folder):
        return self.adapter.read_day(folder)

    def clear(self, inputs, rules=None, check=True, parts=None):
        """Clear one interval. rules: defaults to the rulebook in force at inputs.time (the latest if it has none)."""
        return clear(inputs, self.rules_for(inputs.time, rules), check=check, parts=parts)

    def clear_day(self, day, shift_factors=None, resource_nodes=None, rules=None, times=None, progress=True, carry=(), anchor=None, commit=False, sparse=False, parts=None, **options):
        """Clear every interval of a day.

        day             what read_day() returned, or any iterable of Inputs
        shift_factors   constraint x node, applied to every interval (a dict time -> table for one per interval)
        resource_nodes  resource -> node
        rules           one rulebook for every interval. Default: the rulebook in force at each interval's time
        times           clear only these intervals
        carry           () clears each interval from its own tables (a replay). ('output', 'ramp', 'soc') or any of
                        them starts each interval from where the one before ended (see opensced.clear_sequence)
        anchor          which of the carried 'ramp' and 'soc' are kept as a difference from the day's own tables instead of
                        being rebuilt at every step (see opensced.clear_sequence). Default: all that are carried when
                        `day` came from read_day(), which holds a real past day; none for a list of Inputs, which may
                        be a forecast. () turns it off
        commit          True decides which units are on with a least-cost schedule for the day (opensced.commit) in
                        place of what they did; needs a day from read_day(). A dict is passed to the adapter's
                        commitment_tables (ERCOT: min_hours, must_run). Where the adapter has them, the schedule also gets
                        the battery fleet's offers and, with shift_factors, the day's line limits; storage=False or
                        network=False in the dict leaves one out. A Schedule you solved yourself is applied as it
                        is. The schedule is kept on the result as .schedule
        sparse          True, or the step in hours, when `times` are further apart than the market's interval and each
                        stands for the time until the next (see opensced.clear_sequence). Needs `carry`
        parts           the parts every clearing is built from (see opensced.Part). Default: opensced.default_parts()
        options         passed to the market's adapter, e.g. controllable_loads=False for ERCOT
        -> opensced.DayResult"""
        sf_at = lambda t: shift_factors[t] if isinstance(shift_factors, dict) else shift_factors
        if hasattr(day, 'inputs') and hasattr(day, 'times'):
            ts = list(day.times if times is None else times)
            source = [(t, lambda t=t: day.inputs(t, shift_factors=sf_at(t), resource_nodes=resource_nodes, rules=self.rules_for(t, rules), **options))
                      for t in ts]
        else:
            def given(k, i):
                i = i.copy(notes=dict(i.notes))
                if shift_factors is not None:
                    i.shift_factors = sf_at(i.time if i.time is not None else k)
                if resource_nodes is not None:
                    i.resource_nodes = resource_nodes
                return i
            source = [(i.time if i.time is not None else k, lambda k=k, i=i: given(k, i)) for k, i in enumerate(day)]
        schedule = None
        if commit is not False and commit is not None:
            from opensced.core.commit import Schedule, apply_schedule, commit as solve
            if isinstance(commit, Schedule):
                schedule = commit
            elif hasattr(day, 'commitment_tables'):
                opts = dict(commit) if isinstance(commit, dict) else {}
                extra = {k: opts.pop(k) for k in ('storage', 'network') if k in opts}      # storage=False, network=False: plan without them
                more = day.commitment_extras(shift_factors, resource_nodes, **extra) if hasattr(day, 'commitment_extras') else {}
                schedule = solve(*day.commitment_tables(**opts), **more)
            else:
                raise ValueError('commit=True needs a day from read_day(), which has the whole day to plan on. For a list of Inputs, '
                                 'solve a schedule with opensced.commit(units, system) and pass it as commit=')
            put = day.apply_schedule if hasattr(day, 'apply_schedule') else apply_schedule
            source = [(t, lambda make=make: put(make(), schedule)) for t, make in source]
        if sparse and not carry:
            raise ValueError('sparse sizes what is carried from one interval to the next: pass carry too')
        if carry:
            from opensced.core.sequence import ANCHOR, clear_sequence
            if anchor is None:
                anchor = tuple(a for a in ANCHOR if a in carry) if hasattr(day, 'inputs') and hasattr(day, 'times') else ()
            out = clear_sequence([make for _, make in source], lambda t: self.rules_for(t, rules), carry, progress, anchor, sparse, parts)
            out.schedule = schedule
            return out
        out, n = {}, len(source)
        for k, (t, make) in enumerate(source):
            out[t] = clear(make(), self.rules_for(t, rules), parts=parts)
            if progress and (k + 1 == n or (k + 1) % 24 == 0):
                print(f'  cleared {k + 1:,} of {n:,} intervals', flush=True)
        out = DayResult(out)
        out.schedule = schedule
        return out

    def __repr__(self):
        return (f'Market {self.name!r}: {self.title}\n  intervals of {self.interval_minutes} minutes\n'
                f'  {len(self.rules)} rulebook(s), latest {self.rules.latest.name!r}')


_REGISTRY = {}
PLANNED = ('pjm', 'miso', 'spp', 'caiso', 'nyiso')


def register(market):
    _REGISTRY[market.name] = market


def list_markets():
    """Names of the markets this version can clear."""
    return sorted(_REGISTRY)


def market(name):
    """A market by name: opensced.market('ercot')."""
    key = str(name).lower()
    if key in _REGISTRY:
        return _REGISTRY[key]
    if key in PLANNED:
        raise NotImplementedError(f'{key.upper()} is planned but not built yet. Available now: {", ".join(list_markets())}')
    raise KeyError(f'no market {name!r}. Available: {", ".join(list_markets())}')
