"""The `trades` report: today's round trips from IBKR's fills, with the
original stop from astor's own records -- for the short side, which
IBKR Desktop no longer shows this trader -- and, for what's still held,
the stop and profit taker working at IBKR now: the regular account is
otherwise out of sight. Read-only."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ib_async import IB, ExecutionFilter

from astor.core.order_entry import ACCOUNT_SUFFIX, is_ira
from astor.core.store import TriggerStore
from astor.core.trade_log import (
    Fill,
    Trade,
    attach_carried,
    attach_stops,
    entry_range_pct,
    entry_rvol,
    lot_range_pct,
    lot_rvol,
    round_trips,
    trading_day,
    trading_day_window,
)
from astor.drivers.ibnum import num, num0, o_aux, o_lmt
from astor.drivers.orders import profit_takers, protective_stops, working_orders
from astor.drivers.replay import ReplayDriver

logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")
# Commission reports trail their fills by a few seconds.
COMMISSION_WAIT = 8.0
# How far back astor's own records are searched for a carried position's
# entry: overnight, a weekend, a few days' swing.
CARRIED_LOOKBACK = timedelta(days=10)


def _alias(account: str) -> str:
    return "ira" if is_ira(account) else "reg" if account.endswith(ACCOUNT_SUFFIX["reg"]) else account


async def todays_trades(
    ib: IB, store: TriggerStore, session: date, cache_dir: Path = Path("data/bars"),
    quick: bool = False,
) -> list[Trade]:
    """`quick`, for the warnings before an entry: no waiting on
    commissions, no bars fetched for RVOL -- neither is needed for R."""
    # The times come from this request's own answer, which IBKR sends as
    # '20261020 09:40:05 US/Eastern'. Not from ib.fills(): in a live
    # session that keeps each fill as it first arrived, pushed in a UTC
    # format ib_async reads as the Mac's local time -- three hours late
    # in ET (2026-10-20: NOC entered 09:40, shown 16:40).
    answered = await ib.reqExecutionsAsync(ExecutionFilter())
    # Commissions, though, land only on ib.fills(), a few seconds behind.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + (0 if quick else COMMISSION_WAIT)
    while loop.time() < deadline:
        if all(f.commissionReport.currency for f in ib.fills()):
            break
        await asyncio.sleep(0.25)
    commission = {f.execution.execId: num0(f.commissionReport.commissionAndFees) for f in ib.fills()}
    fills = [
        Fill(
            f.execution.time.astimezone(ET), f.contract.symbol, f.execution.acctNumber,
            num0(f.execution.shares) if f.execution.side == "BOT" else -num0(f.execution.shares),
            num(f.execution.price), commission.get(f.execution.execId, 0.0), f.execution.permId,
        )
        for f in answered
        if f.contract.secType == "STK" and trading_day(f.execution.time.astimezone(ET)) == session
    ]
    # Where each position stood before today's first fill: now, less today.
    positions = await ib.reqPositionsAsync()
    now = {(p.contract.symbol, p.account): num0(p.position) for p in positions}
    net: dict[tuple[str, str], float] = {}
    for f in fills:
        net[f.symbol, f.account] = net.get((f.symbol, f.account), 0.0) + f.shares
    start = {k: now.get(k, 0.0) - n for k, n in net.items()}
    trades = round_trips(fills, start)
    start, end = trading_day_window(session, ET)
    attach_stops(trades, store.stop_records(start, end))
    attach_carried(
        trades, store.earlier_entries(session - CARRIED_LOOKBACK, start),
        {(p.contract.symbol, p.account): num(p.avgCost) for p in positions if num0(p.position)},
    )
    attach_working(trades, await ib.reqAllOpenOrdersAsync())
    if not quick:
        await _attach_rvol(ib, session, trades, cache_dir)
    return trades


def attach_working(trades: list[Trade], open_orders: list) -> None:
    """Each open trade's working stops and profit takers, from IBKR's open
    orders -- the same ones `exit` and `target` act on."""
    for t in trades:
        if not t.is_open:
            continue
        working = working_orders(open_orders, t.symbol, t.account)
        side = "SELL" if t.direction == "long" else "BUY"
        t.stops_now = sorted(o_aux(o.order) for o in protective_stops(working, side))
        t.targets_now = sorted(o_lmt(o.order) for o in profit_takers(working, side))


async def _attach_rvol(ib: IB, session: date, trades: list[Trade], cache_dir: Path) -> None:
    """RVOL at each entry, computed now from today's 1-min bars and the
    symbol's volume curve -- the curve usually from the warm-cache cron's
    cache. IBKR revises intraday volume after the fact, so this can differ
    a little from what live saw at the time; it is the same for every
    trade, though, which is the point of a report."""
    symbols = sorted({t.symbol for t in trades if t.opened_at is not None})
    # Evening fills already count toward the next trading day, which has
    # no bars yet.
    if not symbols or session > datetime.now(ET).date():
        return
    ref = ReplayDriver(ib, session, "1 min", cache_dir)
    try:
        bars, curves = await asyncio.gather(ref.fetch_bars(symbols), ref.fetch_volume_curve(symbols))
    except Exception:
        logger.exception("RVOL not read; the report goes without it")
        return
    for t in trades:
        t.rvol = entry_rvol(t, bars.get(t.symbol, []), curves.get(t.symbol))
        t.adr1_pct = entry_range_pct(t, bars.get(t.symbol, []))
        for lot in t.lots:
            lot.rvol = lot_rvol(lot, bars.get(t.symbol, []), curves.get(t.symbol))
            lot.adr1_pct = lot_range_pct(lot, bars.get(t.symbol, []))


# -- the trader's Google Sheet ----------------------------------------------------

PT = ZoneInfo("America/Los_Angeles")  # the sheet's times
SHEET_FIRST_ROW = 2  # new trades go in at the top, under the header

# The sheet's 28 columns, A..AB: a value astor knows, a formula of the
# sheet's own ({r}: the row), or "" for the trader's own (cap, grade,
# sleep, day/swing, method, notes). The formulas are copied from the sheet
# (2026-12-19) -- a paste writes every cell it covers, so they go in too.
SHEET_COLUMNS = (
    "name", "acct", "", "rv20", "", "",
    "=P{r}/H{r}",                                      # G  R:R, price-based
    "risk", "bought", "si", "", "qty", "entry", "curr", "stop",
    "=(N{r}-M{r})/M{r}*J{r}",                          # P  Gain
    "=M{r}+M{r}*3*H{r}*J{r}",                          # Q  3R
    "=max(0,($M{r}-$O{r})*J{r}/$M{r})",                # R  M-loss
    "", "adr",
    "=L{r}*N{r}*AB{r}",                                # U  Pos
    "sold",
    "=($N{r}-$M{r})*$L{r}*$J{r}*$AB{r}-MAX(if($AB{r}=1,2,6), 2*L{r}*0.005)",  # W  P&L
    "=(O{r}-M{r})*L{r}*J{r}*AB{r}-MAX(if($AB{r}=1,2,6), 2*L{r}*0.005)",       # X  Max l
    "=NETWORKDAYS(I:I, if(isblank(V:V), today(), V:V))",                      # Y  D
    "", "", "fx",
)


def stop_at(moves: list[dict], t: Trade, lot, when: datetime) -> float | None:
    """The stop in force at `when`: the last one astor moved it to since
    the lot's entry, else the one it was sent with. Of a split stop's
    prices, the farthest from the entry -- what was at risk."""
    mine = [
        m for m in moves
        if m["symbol"] == t.symbol and m["account"] == t.account and m["time"] <= when
        and (lot.time is None or m["time"] >= lot.time)
    ]
    if not mine:
        return lot.stop
    stops = mine[-1]["stops"]
    return min(stops) if t.direction == "long" else max(stops)


def _sheet_time(at: datetime) -> str:
    at = at.astimezone(PT)
    return f"{at.month}/{at.day}/{at:%y} {at.hour}:{at:%M}"


def sheet_rows(trades: list[Trade], moves: list[dict]) -> tuple[list[str], int]:
    """The day's exits as the sheet's rows, tab-separated, newest first --
    one per exit order, as the sheet keeps partial exits -- and how many
    lots are still open (left out: their row goes in when they close)."""
    exits = []
    still_open = 0
    for t in trades:
        for lot in t.lots:
            still_open += lot.remaining > 1e-9
            for e in lot.exits:
                exits.append((t, lot, e))
    exits.sort(key=lambda x: (x[1].time or x[2].time, x[2].time), reverse=True)
    rows = []
    for i, (t, lot, e) in enumerate(exits):
        stop = stop_at(moves, t, lot, e.time)
        values = {
            "name": t.symbol,
            "acct": _alias(t.account),
            "rv20": f"{lot.rvol:.2f}" if lot.rvol is not None else "",
            "risk": f"{abs(lot.price - lot.stop) / lot.price:.4%}" if lot.price and lot.stop else "",
            "bought": _sheet_time(lot.time) if lot.time else "",
            "si": "1" if t.direction == "long" else "-1",
            "qty": f"{e.shares:g}",
            "entry": _num(lot.price) if lot.price is not None else "",
            "curr": _num(e.price),
            "stop": _num(stop) if stop is not None else "",
            "adr": f"{lot.adr1_pct:.2f}%" if lot.adr1_pct is not None else "",
            "sold": _sheet_time(e.time),
            "fx": "1",  # USD
        }
        r = SHEET_FIRST_ROW + i
        rows.append("\t".join(c.format(r=r) if c.startswith("=") else values.get(c, "") for c in SHEET_COLUMNS))
    return rows, still_open


def _prices(ps: list[float]) -> str:
    """One working order's price, or a split stop's, '/' between."""
    return "/".join(f"{p:.2f}" for p in ps) or "none"


def _tin(t: Trade, lot) -> str:
    """When a lot was entered: the time today, with the date for one
    carried in from an earlier day, 'earlier' when not known."""
    if lot.time is None:
        return "earlier"
    return f"{lot.time:%m-%d %H:%M}" if t.carried and lot is t.lots[0] else f"{lot.time:%H:%M:%S}"


def _num(x: float | None) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".") if x is not None else "--"


def format_trades(trades: list[Trade], color: Callable[[str, float], str] = lambda s, v: s) -> list[str]:
    """The table: a trade's entry on its first line, then one line per exit
    order -- its time, shares, price and its own P&L and R -- and a last
    'open' line for shares still held. The day's total at the bottom.
    `color` paints a P&L cell by its sign."""
    if not trades:
        return ["  No trades today."]
    # A split stop's prices widen its column for every row.
    ws = max([8] + [len(_prices(t.stops_now)) for t in trades])
    wi = max([8] + [len(_tin(t, lot)) for t in trades for lot in t.lots])
    wt = max([8] + [len(_prices(t.targets_now)) for t in trades])
    head = (
        f"  {'SYM':<6} {'ACCT':<4} {'SIDE':<5} {'SHARES':>6}  {'IN':>{wi}} {'ENTRY':>9} {'RVOL':>5} {'ADR1':>5}"
        f"  {'OUT':>8} {'SH OUT':>6} {'EXIT':>9}  {'INIT STP':>8} {'LIMIT':>8}  {'CUR STP':>{ws}} {'TARGET':>{wt}}"
        f"  {'P&L':>9} {'R':>6}"
    )
    lines = [head]
    blank_in = " " * len(f"  {'':<6} {'':<4} {'':<5} {'':>6}  {'':>{wi}} {'':>9} {'':>5} {'':>5}")
    total = 0.0
    for t in trades:
        for n, lot in enumerate(t.lots):
            tin = _tin(t, lot)
            rvol = f"{lot.rvol:.2f}" if lot.rvol is not None else "--"
            adr1 = f"{lot.adr1_pct:.1f}%" if lot.adr1_pct is not None else "--"
            stop = f"{lot.stop:.2f}" if lot.stop is not None else "--"
            limit = f"{lot.limit:.2f}" if lot.limit is not None else "--"
            # The trade's name on its first entry; an add shows its own
            # entry, under it.
            name = (
                f"  {t.symbol:<6} {_alias(t.account):<4} {t.direction:<5}" if n == 0
                else f"  {'':<6} {'':<4} {'add':<5}"
            )
            entry_cols = f"{name} {lot.shares:>6g}  {tin:>{wi}} {_num(lot.price):>9} {rvol:>5} {adr1:>5}"
            risk_cols = f"  {stop:>8} {limit:>8}"
            # Now: on the line for shares still held, blank beside an exit
            now_cols = f"  {_prices(t.stops_now):>{ws}} {_prices(t.targets_now):>{wt}}"
            no_now = f"  {'':>{ws}} {'':>{wt}}"
            rows = []
            for e in lot.exits:
                pnl, r = lot.pnl(e, t.direction), lot.r(e, t.direction)
                if pnl is not None:
                    total += pnl
                    pnl_s = color(f"{pnl:>+9,.2f}", pnl)
                    r_s = color(f"{r:>+6.2f}", pnl) if r is not None else f"{'--':>6}"
                else:
                    pnl_s, r_s = f"{'--':>9}", f"{'--':>6}"
                rows.append(f"  {e.time:%H:%M:%S} {e.shares:>6g} {_num(e.price):>9}{risk_cols}{no_now}  {pnl_s} {r_s}")
            if lot.remaining > 1e-9:
                rows.append(f"  {'open':>8} {lot.remaining:>6g} {'--':>9}{risk_cols}{now_cols}  {'--':>9} {'--':>6}")
            for i, row in enumerate(rows):
                lines.append((entry_cols if i == 0 else blank_in) + row)
    lines.append(f"{'net':>{len(blank_in) + 47 + ws + wt + 3}}  {color(f'{total:>+9,.2f}', total)}")
    lines.append(
        "  Each entry on its own line ('add' for a later one), its exits under it, matched oldest entry "
        "first; P&L net of commissions. A position carried in from an earlier day shows its entry, "
        "with the date, when astor placed it and saw it fill. INIT STP and LIMIT are what each entry was sent with; CUR STP and "
        "TARGET what's working at IBKR now, on the line for shares still held ('/' between a split "
        "stop's prices); RVOL and ADR1 "
        "(today's range, % of price) at each entry."
    )
    return lines
