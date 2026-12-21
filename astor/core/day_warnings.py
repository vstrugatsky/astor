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
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time

from astor.core.trade_log import Lot, Trade, trading_day

AFTERNOON = time(15, 0)  # 12:00 PT: no direction warning from here
MORNING_FROM = time(4, 0)  # nor before the pre-market opens

_RED, _GREY, _RESET = "\033[31m", "\033[90m", "\033[0m"


@dataclass(frozen=True)
class LotR:
    """One of today's entries, in R: its exits plus what's still open."""

    symbol: str
    direction: str
    at: datetime
    r: float
    open: bool  # shares still held, valued at the current price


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
            out.append(LotR(t.symbol, t.direction, lot.time, dollars / (abs(lot.price - stop) * lot.shares), held))
    return out, skipped


def _r(x: float) -> str:
    return f"{x:+.2f}R".replace("-", "−")


def warnings(
    rs: list[LotR], skipped: list[str], symbol: str, direction: str, now: datetime,
) -> list[str]:
    """The red lines for an entry in `symbol` `direction` at `now`, and a
    grey one for each trade that way left out of them."""
    mine = [x for x in rs if x.direction == direction]
    out = []
    total = sum(x.r for x in mine)
    if mine and total < 0 and MORNING_FROM <= now.time() < AFTERNOON:
        parts = ", ".join(f"{x.symbol} {_r(x.r)}{' open' if x.open else ''}" for x in mine)
        out.append(f"{_RED}✗ {direction} is negative today: {_r(total)} -- {parts}{_RESET}")
    lost = [x for x in mine if x.symbol == symbol and x.r < 0]
    if lost:
        parts = ", ".join(f"{_r(x.r)}{' open' if x.open else ''} from {x.at:%H:%M}" for x in lost)
        out.append(f"{_RED}✗ {symbol} already lost {direction} today: {parts}{_RESET}")
    out += [f"{_GREY}- {s}{_RESET}" for s in skipped if f" {direction} at " in s]
    return out
