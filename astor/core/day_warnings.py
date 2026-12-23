"""Trader's Mate, part two: the day so far, in red before an entry.

The year's trades (2026-12-21, entries before 12:00 PT): a trade in a
direction already losing that day won 21% and lost 18R; one back into a
ticker that already lost that way, 2 wins in 26. Later trades with
neither did as well as the day's first. So, under the checklist:

    1. this direction is negative today -- every trade entered today
       that way, its exits and what's still open at the current price.
       Not from 12:00 PT (15:00 ET) on: the afternoon's entries are the
       planned swings, a different trade.
    2. this ticker already lost this way today -- an exit or what's
       still open, at any hour.

R is the sheet's, price-based: the move against the original stop --
the one the entry was sent with, or track/trail measured from -- else
the stop working at IBKR now. A trade with neither isn't counted, and
the lines say so. Trades held from an earlier day aren't today's.

Shown, never enforced, like the checklist.

Above them, in bold, the minute: an entry before 9:55 ET. The year's
entries in the first 25 minutes won 31% and lost 27R, and only 3 of 80
made 2R (2026-12-23) -- the checklist's ENTRY TIME item, said louder.

Under warning 2, the re-entry signal, from the year's losing first trades
re-entered on a rule (2026-12-22): a close back past the exit by a
quarter of the day's range so far -- ADR(1), capped at 10% of the low,
as trail's avwap rule measures it -- was the one signal ahead in both
halves of the year and with both exits, trail's or the close (62
re-entries, half won). One already 5% or more the trade's way on the day
lost with any signal. And a ticker exited today gets a RE-ENTRY alert
when a close comes within reach of that signal -- 0.2x the range past
the exit -- until 15:00 ET, the window the test covered.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from astor.core.checklist import EARLY_UNTIL, OPEN
from astor.core.trade_log import Lot, Trade, trading_day

AFTERNOON = time(15, 0)  # 12:00 PT: no direction warning from here
MORNING_FROM = time(4, 0)  # nor before the pre-market opens

REENTRY_AT, REENTRY_NEAR = 0.25, 0.20  # x the day's range past the exit
CHASED_PCT = 5.0  # this far the trade's way on the day, a re-entry lost
REENTRY_UNTIL = time(15, 0)

_RED, _GREY, _YELLOW, _BOLD, _RESET = "\033[31m", "\033[90m", "\033[33m", "\033[1m", "\033[0m"


@dataclass(frozen=True)
class LotR:
    """One of today's entries, in R: its exits plus what's still open."""

    symbol: str
    direction: str
    at: datetime
    r: float
    open: bool  # shares still held, valued at the current price
    exit: float | None = None  # the last exit's price, if any


def _stop(t: Trade, lot: Lot) -> float | None:
    if lot.stop is not None:
        return lot.stop
    if t.stop is not None:
        return t.stop
    if t.stops_now:
        # A split stop: the farthest from the entry, what's at risk
        return min(t.stops_now) if t.direction == "long" else max(t.stops_now)
    return None


def day_rs(
    trades: list[Trade], day: date, prices: dict[str, float | None],
) -> tuple[list[LotR], list[str]]:
    """Each of `day`'s entries in R, and a line for each that couldn't be
    counted. `prices`: the current price of each symbol still held."""
    out, skipped = [], []
    for t in trades:
        sign = 1 if t.direction == "long" else -1
        for lot in t.lots:
            if lot.time is None or lot.price is None or trading_day(lot.time) != day:
                continue
            what = f"{t.symbol} {t.direction} at {lot.time:%H:%M}"
            stop = _stop(t, lot)
            if stop is None or stop == lot.price or not lot.shares:
                skipped.append(f"{what}: no stop known, not counted")
                continue
            dollars = sum(sign * (e.price - lot.price) * e.shares for e in lot.exits)
            held = lot.remaining > 1e-9
            if held:
                price = prices.get(t.symbol)
                if price is None:
                    skipped.append(f"{what}: no price now, not counted")
                    continue
                dollars += sign * (price - lot.price) * lot.remaining
            last = lot.exits[-1].price if lot.exits else None
            out.append(LotR(t.symbol, t.direction, lot.time, dollars / (abs(lot.price - stop) * lot.shares), held, last))
    return out, skipped


def _r(x: float) -> str:
    return f"{x:+.2f}R".replace("-", "−")


def warnings(
    rs: list[LotR], skipped: list[str], symbol: str, direction: str, now: datetime,
    price: float | None = None, day_range: float | None = None, prev_close: float | None = None,
) -> list[str]:
    """The red lines for an entry in `symbol` `direction` at `now`, and a
    grey one for each trade that way left out of them. `price`,
    `day_range` (ADR(1)) and `prev_close` feed the re-entry signal under
    warning 2."""
    mine = [x for x in rs if x.direction == direction]
    out = []
    if OPEN <= now.time() < EARLY_UNTIL:
        out.append(f"{_BOLD}{_RED}✗ {now:%H:%M} ET, before 9:55 (6:55 PT): entries in the first 25 minutes"
                   f" won 31% and lost 27R this year; 3 of 80 made 2R. Wait for 9:55?{_RESET}")
    total = sum(x.r for x in mine)
    if mine and total < 0 and MORNING_FROM <= now.time() < AFTERNOON:
        parts = ", ".join(f"{x.symbol} {_r(x.r)}{' open' if x.open else ''}" for x in mine)
        out.append(f"{_RED}✗ {direction} is negative today: {_r(total)} -- {parts}{_RESET}")
    lost = [x for x in mine if x.symbol == symbol and x.r < 0]
    if lost:
        parts = ", ".join(f"{_r(x.r)}{' open' if x.open else ''} from {x.at:%H:%M}" for x in lost)
        out.append(f"{_RED}✗ {symbol} already lost {direction} today: {parts}{_RESET}")
        exited = [x for x in lost if not x.open and x.exit is not None]
        if exited:
            last = max(exited, key=lambda x: x.at)
            assert last.exit is not None
            out += reentry_lines(direction, last.exit, price, day_range, prev_close)
    out += [f"{_GREY}- {s}{_RESET}" for s in skipped if f" {direction} at " in s]
    return out


# -- re-entry --------------------------------------------------------------


def _past(direction: str, a: float, b: float) -> float:
    """How far `a` is past `b` the trade's way."""
    return a - b if direction == "long" else b - a


def reentry_level(direction: str, exit_px: float, day_range: float) -> float:
    return exit_px + REENTRY_AT * day_range if direction == "long" else exit_px - REENTRY_AT * day_range


def day_change(direction: str, price: float, prev_close: float) -> float:
    """% from yesterday's close, the trade's way."""
    return _past(direction, price, prev_close) / prev_close * 100


def _change_text(direction: str, price: float | None, prev_close: float | None) -> str:
    if price is None or not prev_close:
        return ""
    chg = day_change(direction, price, prev_close)
    words = f"{chg:+.1f}% {direction}'s way on the day"
    if chg >= CHASED_PCT:
        return f"{_RED}✗ {words}: re-entries {CHASED_PCT:g}%+ that way lost{_RESET}"
    return words


def reentry_lines(
    direction: str, exit_px: float, price: float | None, day_range: float | None,
    prev_close: float | None,
) -> list[str]:
    """Under warning 2: where the re-entry signal is, whether a price has
    reached it, and how far the day has gone already."""
    out: list[str] = []
    if day_range:  # none before the open: no signal to give
        level = reentry_level(direction, exit_px, day_range)
        side = "over" if direction == "long" else "under"
        where = ""
        if price is not None:
            reached = round(_past(direction, price, level), 6) >= 0
            where = f" -- {'reached' if reached else 'not yet'}, now {price:.2f}"
        out.append(f"{_YELLOW}  re-entry signal: a close {side} {level:.2f} (exit {exit_px:.2f}"
                   f" + {REENTRY_AT:g}x today's range {day_range:.2f}){where}{_RESET}")
    if change := _change_text(direction, price, prev_close):
        out.append(f"  {change}")
    return out


@dataclass
class ExitWatch:
    """A position closed today: the RE-ENTRY alert waits for a close
    REENTRY_NEAR x the day's range past its exit, once."""

    symbol: str
    direction: str  # the trade's that was closed
    exit_px: float
    at: datetime
    alerted: bool = False

    def on_close(
        self, close: float, end: datetime, day_range: float | None, prev_close: float | None,
    ) -> str | None:
        """The alert's text, the first time a close is near enough."""
        if self.alerted or not day_range or end.time() > REENTRY_UNTIL or end < self.at + timedelta(minutes=1):
            return None
        past = _past(self.direction, close, self.exit_px) / day_range
        if round(past, 6) < REENTRY_NEAR:  # cent prices: 0.2 must not miss on float noise
            return None
        self.alerted = True
        side = "over" if self.direction == "long" else "under"
        level = reentry_level(self.direction, self.exit_px, day_range)
        text = (f"close {close:.2f} is {past:.2f}x today's range {side} your exit {self.exit_px:.2f}"
                f" -- the re-entry signal is a close {side} {level:.2f} ({REENTRY_AT:g}x)")
        if change := _change_text(self.direction, close, prev_close):
            text += f"; {change}"
        return text
