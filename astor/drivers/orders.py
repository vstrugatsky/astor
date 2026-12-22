"""Order placement: `trail` moving stops to breakeven and exiting, and the
console's own order commands -- `enter`, `stop`, `cancel`, `exit`. The one
place that talks to IBKR orders.

Two things make this work against orders the trader enters by hand, both
verified against the live gateway on 2026-10-11:

  * The session must connect as client ID 0 and call reqAutoOpenOrders(True).
    IBKR only lets an API client modify or cancel orders it owns; client 0 is
    the one that manual orders get bound to (they show up with negative
    order IDs). A hand edit in IBKR Desktop afterwards keeps the binding.
  * A modify is sent on a *copy* of the order. ib_async writes IBKR's echo of
    the order back onto the tracked one, so its auxPrice only changes when
    IBKR confirms -- mutating it in place would "confirm" instantly.

Exit = cancel the stops, wait for IBKR to confirm the cancels, then send the
exit. The same in both accounts: in the IRA a working SELL stop plus a SELL
exit reads to IBKR as a possible short sale and is refused; in the regular
account both could fill in a fast move and leave an unintended short. The
position is unprotected only between the cancel confirming and the exit
arriving, well under a second when tested.

A position's protective stop may be several orders -- `stop SYM 1/2 P1 1/2 P2`
splits it into tranches -- so everything here works on the list of them.

An entry also carries a profit taker: a GTC limit attached beside the stop,
the pair one-cancels-all at IBKR (a bracket). It lives only as long as the
stop is one order: splitting the stop, or trailing on more than one rule,
cancels it -- a target is an offensive exit, trailing a defensive one. A
whole exit cancels it before anything else, since a limit left working on a
flat position could open one the other way; a partial sale shrinks it with
the stops, so the pair never covers more than is held -- squeezed down for
the moment the sale goes in, which the IRA would otherwise refuse.

The trail exit is IBKR's Adaptive algo on a market order: guaranteed to fill,
but it works the order inside the spread first rather than taking the far
side at once -- the point on wide-spread names. Adaptive is regular-hours
only, which is fine: trail acts on RTH 1-min closes only.
"""

from __future__ import annotations

import asyncio
import copy
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, time
from zoneinfo import ZoneInfo

from ib_async import IB, Contract, Order, TagValue, Trade

from astor.core.order_entry import ADAPTIVE, EnterRequest
from astor.core.tracking import TrackedTrade
from astor.drivers.ibnum import dec, num, num0, o_aux, o_lmt, o_qty

ET = ZoneInfo("America/New_York")

# IBKR's overnight session, 20:00 to 4:00 ET: a limit sent in it works there
# only with includeEarly -- EARLY+DAY in IBKR Desktop, which needs IB Gateway
# 10.53 -- and outsideRth alone waits until 4:00 (2026-12-14). Outside it
# the day's EARLY session is over, so the flag would change nothing.
OVERNIGHT_FROM, OVERNIGHT_TO = time(20, 0), time(4, 0)


def is_overnight(now: datetime) -> bool:
    """`now` (ET) in the overnight session, 20:00 to 4:00 -- including
    the 20:00-21:00 break, when nothing trades either."""
    return now.time() >= OVERNIGHT_FROM or now.time() < OVERNIGHT_TO


def _outside_rth(order: Order, now: datetime | None) -> None:
    """A limit that works outside regular hours: pre- and after-market,
    and overnight when sent overnight."""
    order.outsideRth = True
    order.includeEarly = is_overnight(now or datetime.now(ET))


# How long IBKR gets to confirm a modify, a cancel or a new order before it
# counts as failed. Each took under a second against the gateway.
CONFIRM_TIMEOUT = 10.0

# How long a target's cancel gets to take its one-cancels-all stop with it.
# PCOR's and NVDA's had gone by the next read, well under a second; a stop
# still working after this is taken to be staying -- and the wait is only
# that long where one does stay.
OCA_SETTLE = 3.0

# How long an exit gets to fill before it is reported as still working.
# Not a deadline on the order -- it stays working either way.
FILL_REPORT_TIMEOUT = 120.0

# Normal works the order inside the spread for longer than Urgent does. A
# giveback exit is not seconds-urgent; the price on a wide spread is. The
# console's default, adn, is the same; adu is there for fast movers.
ADAPTIVE_PRIORITY = "Normal"


def _adaptive(order: Order, priority: str) -> None:
    order.orderType = "MKT"
    order.algoStrategy = "Adaptive"
    order.algoParams = [TagValue("adaptivePriority", priority)]

# The 15:59 exit has about a minute before the close: a fill matters more
# than the spread there.
EOD_ADAPTIVE_PRIORITY = "Urgent"

_WORKING = ("PreSubmitted", "Submitted")
_CANCELLED = ("Cancelled", "ApiCancelled")


@dataclass
class Outcome:
    """What happened, for the alert line and the store. `ok` False means a
    step failed and the trader needs to look at the position."""

    ok: bool
    text: str
    extras: dict = field(default_factory=dict)


def _tick(price: float) -> float:
    return 0.01 if price >= 1.0 else 0.0001


def breakeven_price(trade: TrackedTrade) -> float:
    """Entry rounded to a valid tick, away from a loss: up for a long, down
    for a short. avgCost carries commissions and many decimals; rounding the
    other way would put a "breakeven" stop a fraction below breakeven."""
    tick = _tick(trade.entry)
    steps = trade.entry / tick
    n = math.ceil(steps - 1e-6) if trade.direction == "long" else math.floor(steps + 1e-6)
    return round(n * tick, 4)


async def _wait_for(cond: Callable[[], bool], timeout: float = CONFIRM_TIMEOUT) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while not cond():
        if asyncio.get_running_loop().time() > deadline:
            return False
        await asyncio.sleep(0.1)
    return True


# Codes IBKR sends on an order that went through. 481, "Order size was
# reduced": a bracket child resized, its one-cancels-all sibling cut to
# match -- MRNA, 2026-12-17, the target's 481 read as a failed squeeze.
_NOTICES = {481}

# "Invalid time in force:GTC": EARLY+GTC on a name with no overnight trading.
EARLY_REFUSED = 10052


def _errors_since(trade: Trade, n: int) -> list[str]:
    """IBKR errors recorded on `trade` after its first `n` log entries."""
    return [f"{e.errorCode} {e.message}" for e in trade.log[n:] if e.errorCode and e.errorCode not in _NOTICES]


def working_orders(open_trades: list[Trade], symbol: str, account: str) -> list[Trade]:
    return [
        t
        for t in open_trades
        if t.contract.symbol == symbol
        and t.order.account == account
        and t.orderStatus.status in _WORKING
    ]


def protective_stops(working: list[Trade], exit_side: str) -> list[Trade]:
    """The stops protecting a held position: working STPs on the exit side,
    not counting one attached to an entry that hasn't filled yet -- that
    one protects shares not yet held."""
    parents = {t.order.orderId for t in working if t.order.orderId}
    return [
        t
        for t in working
        if t.order.orderType == "STP"
        and t.order.action == exit_side
        and t.order.parentId not in parents
    ]


async def fresh_position(ib: IB, symbol: str, account: str) -> float:
    """The position as IBKR has it now -- a round trip, not ib_async's
    cached copy, which can trail a fill that just happened. IBKR answers in
    order, so any fill it reported first is in this answer."""
    positions = await asyncio.wait_for(ib.reqPositionsAsync(), CONFIRM_TIMEOUT)
    return sum(
        num0(p.position) for p in positions
        if p.account == account and p.contract.symbol == symbol
    )


def profit_takers(working: list[Trade], exit_side: str) -> list[Trade]:
    """The profit takers on a held position: working GTC limits on the exit
    side, not counting one attached to an entry that hasn't filled yet.
    GTC tells a target from astor's own limit exits, which are DAY."""
    parents = {t.order.orderId for t in working if t.order.orderId}
    return [
        t
        for t in working
        if t.order.orderType == "LMT"
        and t.order.action == exit_side
        and t.order.tif == "GTC"
        and t.order.parentId not in parents
    ]


def unbound_problem(trades: list[Trade]) -> str | None:
    """Why astor can't act on `trades`, if some aren't its to change: an
    order placed in IBKR Desktop -- a separate login from the gateway's --
    shows up with order ID 0, and IBKR lets no API client modify or cancel
    it. astor's own orders, even ones edited in Desktop since, are fine.
    None when every order is astor's."""
    foreign = [t for t in trades if t.order.orderId == 0]
    if not foreign:
        return None
    what = ", ".join(_describe_one(t.order) for t in foreign)
    one = len(foreign) == 1
    return (
        f"{'the' if one else 'these'} {what} {'was' if one else 'were'} placed in IBKR Desktop, "
        f"so astor can't change {'it' if one else 'them'} -- cancel {'it' if one else 'them'} "
        "there, or set all of this position's orders here"
    )


def _describe_one(o: Order) -> str:
    if o.orderType == "STP":
        return f"{o_qty(o):g}@{o_aux(o):.2f} stop"
    if o.orderType == "LMT":
        return f"{o.action} {o_qty(o):g} LMT {o_lmt(o):.2f}"
    return f"{o.action} {o_qty(o):g} {o.orderType}"


def _fmt_prices(stops: list[Trade]) -> str:
    return ", ".join(f"{o_qty(t.order):g}@{o_aux(t.order):.2f}" for t in stops)


def _fmt_targets(targets: list[Trade]) -> str:
    return ", ".join(f"{o_qty(t.order):g}@{o_lmt(t.order):.2f}" for t in targets)


def entry_orders(
    req: EnterRequest, account: str, in_rth: bool = True, now: datetime | None = None
) -> tuple[Order, Order | None, Order | None]:
    """The entry, DAY, and attached to it the stop loss and the profit
    taker (`req.target`), both GTC. IBKR holds attached orders until the
    entry fills and cancels them with it; the two children are one-cancels-
    all, a fill on either cutting the other. The target fills in regular
    hours only, like the stop.

    A limit is a cap on the price, not a resting order: in regular hours
    it goes as an Adaptive limit -- worked inside the spread, never past
    the limit -- at Normal or Urgent priority. Outside them Adaptive can't
    run, so it is a plain limit that works pre- and after-market -- the
    way in before the open for a short, which IBKR Desktop doesn't offer
    this trader. A stop entry with a cap is a stop-limit. The stop still
    triggers in regular hours only: pre-market prints are thin."""
    parent = Order(
        action=req.action, totalQuantity=req.qty, tif="DAY", account=account
    )
    if req.order_type in ADAPTIVE:
        _adaptive(parent, ADAPTIVE[req.order_type])
    elif req.order_type == "LMT":
        parent.orderType = "LMT"
        parent.lmtPrice = dec(req.price)
        if in_rth:
            parent.algoStrategy = "Adaptive"
            parent.algoParams = [TagValue("adaptivePriority", "Urgent" if req.urgent else "Normal")]
        else:
            _outside_rth(parent, now)
    elif req.order_type == "STP LMT":
        parent.orderType = "STP LMT"
        parent.auxPrice = dec(req.price)
        parent.lmtPrice = dec(req.cap)
    else:
        parent.orderType = req.order_type
        if req.order_type == "STP":
            parent.auxPrice = dec(req.price)
    exit_side = "SELL" if req.action == "BUY" else "BUY"
    # The target works in every session, overnight too (EARLY+GTC): a
    # limit at the trader's price, so a thin print fills it no worse. The
    # stop waits for regular hours, where a thin print can't set it off.
    target = None if req.target is None else Order(
        action=exit_side,
        totalQuantity=req.qty,
        orderType="LMT",
        lmtPrice=req.target,
        tif="GTC",
        outsideRth=True,
        includeEarly=True,
        account=account,
    )
    if req.stop is None:
        return parent, None, target
    child = Order(
        action=exit_side,
        totalQuantity=req.qty,
        orderType="STP",
        auxPrice=req.stop,
        tif="GTC",
        account=account,
    )
    return parent, child, target


def exit_order(
    action: str, qty: float, account: str, order_type: str = "ADN",
    price: float | None = None, priority: str | None = None, now: datetime | None = None,
) -> Order:
    """A DAY exit. An LMT exit is allowed outside regular hours -- the one
    exit that can be, since MKT and Adaptive only work in them. `priority`
    overrides an Adaptive type's own (trail's end-of-day exit)."""
    order = Order(action=action, totalQuantity=qty, tif="DAY", account=account)
    if order_type in ADAPTIVE:
        _adaptive(order, priority or ADAPTIVE[order_type])
    elif order_type == "LMT":
        order.orderType = "LMT"
        order.lmtPrice = dec(price)
        _outside_rth(order, now)
    else:
        order.orderType = "MKT"
    return order


def describe_order(o: Order) -> str:
    priority = f" ({o.algoParams[0].value})" if o.algoParams else ""
    if o.algoStrategy == "Adaptive" and o.orderType == "LMT":
        kind = f"Adaptive LMT {o_lmt(o):.2f}{priority}"
    elif o.algoStrategy == "Adaptive":
        kind = f"Adaptive market{priority}"
    elif o.orderType == "LMT":
        kind = f"LMT {o_lmt(o):.2f}"
    elif o.orderType == "STP":
        kind = f"STP {o_aux(o):.2f}"
    elif o.orderType == "STP LMT":
        kind = f"STP {o_aux(o):.2f} LMT {o_lmt(o):.2f}"
    else:
        kind = o.orderType
    # as IBKR Desktop names it
    tif = f"EARLY+{o.tif}" if getattr(o, "includeEarly", False) else o.tif
    return f"{o.action} {o_qty(o):g} {kind} {tif}"


class _OrderBase:
    def __init__(
        self,
        ib: IB,
        dry_run: bool,
        notify: Callable[[str, str], None],
        notify_fill: Callable[[str, float, float], None],
    ):
        self.ib = ib
        self.dry_run = dry_run
        # (symbol, text) -- for what happens after a call returns
        self.notify = notify
        # (symbol, signed shares, price) -- an exit's fill
        self.notify_fill = notify_fill
        self._tasks: set[asyncio.Task] = set()

    def _tag(self) -> str:
        return "[dry run] would " if self.dry_run else ""

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _modify(
        self, t: Trade, price: float | None = None, qty: float | None = None,
        lmt: float | None = None,
    ) -> tuple[bool, str]:
        """Modify a working order's stop price, limit price and/or size; True
        once IBKR echoes them back."""
        n = len(t.log)
        m = copy.copy(t.order)
        # A bracket's children went in untransmitted, all but the last, and
        # a copy that keeps that is only staged at IBKR: never sent, never
        # echoed.
        m.transmit = True
        if price is not None:
            m.auxPrice = dec(price)
        if lmt is not None:
            m.lmtPrice = dec(lmt)
        if qty is not None:
            m.totalQuantity = dec(qty)
        self.ib.placeOrder(t.contract, m)

        # Only what changed is compared: IBKR's echo of a field never set
        # (a stop's limit) needn't match the copy's.
        def echoed() -> bool:
            return (
                (price is None or abs(o_aux(t.order) - o_aux(m)) < 1e-9)
                and (lmt is None or abs(o_lmt(t.order) - o_lmt(m)) < 1e-9)
                and o_qty(t.order) == o_qty(m)
            )

        await _wait_for(lambda: echoed() or bool(_errors_since(t, n)))
        errors = _errors_since(t, n)
        return echoed() and not errors, "; ".join(errors)

    async def _cancel(self, trades: list[Trade]) -> tuple[list[Trade], list[Trade], list[Trade]]:
        """Cancel `trades` and wait for IBKR's answer on each. Returns
        (cancelled, filled first, unconfirmed)."""
        for t in trades:
            self.ib.cancelOrder(t.order)
        await _wait_for(
            lambda: all(t.orderStatus.status in _CANCELLED + ("Filled",) for t in trades)
        )
        cancelled = [t for t in trades if t.orderStatus.status in _CANCELLED]
        filled = [t for t in trades if t.orderStatus.status == "Filled"]
        stuck = [t for t in trades if t not in cancelled and t not in filled]
        return cancelled, filled, stuck

    async def _place_stop(self, contract: Contract, old: Order, qty: float, price: float) -> Trade:
        new = Order(
            action=old.action,
            totalQuantity=qty,
            orderType="STP",
            auxPrice=price,
            tif=old.tif or "GTC",
            outsideRth=old.outsideRth,
            account=old.account,
        )
        return self.ib.placeOrder(contract, new)

    async def _restore(self, stops: list[Trade]) -> bool:
        placed = [
            await self._place_stop(t.contract, t.order, o_qty(t.order), o_aux(t.order))
            for t in stops
        ]
        return await _wait_for(lambda: all(t.orderStatus.status in _WORKING for t in placed))

    async def _cancel_targets(
        self, targets: list[Trade], stops: list[Trade]
    ) -> tuple[list[Trade], list[Trade], list[Trade], dict[int, Trade], str]:
        """Cancel `targets` and keep the position protected. A bracket's
        target and stop are one-cancels-all at IBKR, and a cancel counts:
        PCOR, 2026-12-16, the target cancelled took the stop with it and
        trail found nothing left to cancel. A stop that goes that way is
        placed again on its own, at its price and size. As _cancel, plus
        {old stop's order id: its replacement} and what went wrong, if
        anything."""
        # Every stop still working, not only those IBKR names in the
        # target's group: on a bracket astor placed itself, ib_async keeps
        # astor's own order object, and IBKR's group is never filled in on
        # it -- NVDA, 2026-12-18, nothing matched and the stop went unseen.
        # A stop outside the group just outlasts OCA_SETTLE and stays.
        siblings = [s for s in stops if s.orderStatus.status in _WORKING]
        cancelled, filled, stuck = await self._cancel(targets)
        if not siblings or not cancelled or filled:
            # A target that filled takes the stop the way it should.
            return cancelled, filled, stuck, {}, ""
        await _wait_for(lambda: all(s.orderStatus.status not in _WORKING for s in siblings), OCA_SETTLE)
        gone = [s for s in siblings if s.orderStatus.status in _CANCELLED]
        if not gone:
            return cancelled, filled, stuck, {}, ""
        # No bigger than what's held: a target that filled in part before
        # its cancel has already reduced the position.
        held = abs(await fresh_position(self.ib, gone[0].contract.symbol, gone[0].order.account))
        replaced = {}
        for s in gone:
            qty = min(o_qty(s.order), held)
            if qty > 0:
                replaced[s.order.orderId] = await self._place_stop(s.contract, s.order, qty, o_aux(s.order))
        ok = await _wait_for(lambda: all(t.orderStatus.status in _WORKING for t in replaced.values()))
        prices = _fmt_prices(gone)
        if not ok:
            return cancelled, filled, stuck, replaced, (
                f"the stop {prices} went with it and was NOT placed again -- POSITION IS UNPROTECTED"
            )
        return cancelled, filled, stuck, replaced, ""

    async def _flatten(
        self, symbol: str, stops: list[Trade], contract: Contract, order: Order, extras: dict
    ) -> Outcome:
        """Cancel `stops`, then send `order`. A refused exit puts the stops
        back; an unanswered one doesn't, since it may still be live."""
        what = describe_order(order)
        if self.dry_run:
            pre = f"cancel stop(s) {_fmt_prices(stops)}, then " if stops else ""
            return Outcome(True, f"{self._tag()}{pre}{what}", extras)

        # 1. cancel the stops and wait for IBKR to say so
        if stops:
            cancelled, filled, stuck = await self._cancel(stops)
            if filled:
                if len(filled) == len(stops):
                    return Outcome(True, "the stop filled while being cancelled -- out", extras)
                restored = await self._restore(cancelled)
                return Outcome(
                    False,
                    f"stop {_fmt_prices(filled)} filled while being cancelled; exit not sent, "
                    + ("the other stops restored -- CHECK THE POSITION" if restored
                       else "the other stops NOT restored -- POSITION IS UNPROTECTED"),
                    extras,
                )
            if stuck:
                return Outcome(
                    False,
                    f"stop cancel NOT confirmed ({_fmt_prices(stuck)}); exit not sent"
                    + (" -- some stops ARE cancelled, CHECK THE POSITION" if cancelled else ""),
                    extras,
                )

        # 2. the exit -- SMART whatever the stop was routed to: Adaptive is
        # SMART-only, so a stop directed at one exchange would otherwise get
        # its exit refused.
        contract = copy.copy(contract)
        contract.exchange = "SMART"
        exit_trade = self.ib.placeOrder(contract, order)
        await _wait_for(
            lambda: exit_trade.orderStatus.status in _WORKING + ("Filled",)
            or exit_trade.isDone()
        )
        lead = "stop cancelled, " if stops else ""
        if exit_trade.orderStatus.status in _WORKING + ("Filled",):
            self._spawn(self._report_fill(symbol, exit_trade))
            return Outcome(
                True,
                f"{lead}{what} sent",
                extras | {"exit_order_id": exit_trade.order.orderId},
            )

        # 3a. no answer at all: the exit may still be live, so putting the
        # stop back could double the sale. Say so and leave it to the trader.
        if not exit_trade.isDone():
            return Outcome(
                False,
                f"exit sent but NOT confirmed (status {exit_trade.orderStatus.status})"
                + ("; stop is cancelled" if stops else "") + " -- CHECK THE POSITION",
                extras,
            )

        # 3b. the exit was refused: put the stops back rather than leave the
        # position naked
        errors = _errors_since(exit_trade, 0)
        refused = f"exit REFUSED ({'; '.join(errors) or exit_trade.orderStatus.status})"
        if not stops:
            return Outcome(False, refused, extras)
        restored = await self._restore(stops)
        return Outcome(
            False,
            f"{refused}; "
            + (f"stop restored at {_fmt_prices(stops)}" if restored
               else "stop NOT restored -- POSITION IS UNPROTECTED"),
            extras,
        )

    async def _report_fill(self, symbol: str, t: Trade) -> None:
        filled = await _wait_for(lambda: t.orderStatus.status == "Filled", FILL_REPORT_TIMEOUT)
        s = t.orderStatus
        if filled:
            self.notify_fill(
                symbol, num0(s.filled) if t.order.action == "BUY" else -num0(s.filled), num(s.avgFillPrice)
            )
        else:
            self.notify(
                symbol,
                f"exit still {s.status} after {FILL_REPORT_TIMEOUT:.0f}s "
                f"({num0(s.filled):g} of {o_qty(t.order):g} filled)",
            )

    # -- shared by trail and the console: whole and partial exits ---------

    async def _find_targets(self, symbol: str, account: str, exit_side: str) -> list[Trade]:
        working = working_orders(await self.ib.reqAllOpenOrdersAsync(), symbol, account)
        return profit_takers(working, exit_side)

    async def drop_targets(self, symbol: str, account: str, exit_side: str) -> Outcome | None:
        """Cancel the position's profit takers, waiting for IBKR to confirm.
        None when there were none. Not ok when one filled first -- the
        position has changed -- or the cancel wasn't confirmed."""
        working = working_orders(await self.ib.reqAllOpenOrdersAsync(), symbol, account)
        targets = profit_takers(working, exit_side)
        if not targets:
            return None
        listed = _fmt_targets(targets)
        if self.dry_run:
            return Outcome(True, f"{self._tag()}cancel target {listed}", {"target_cancelled": listed})
        if why := unbound_problem(targets):
            return Outcome(False, why)
        cancelled, filled, stuck, replaced, lost = await self._cancel_targets(
            targets, protective_stops(working, exit_side)
        )
        if filled:
            return Outcome(False, f"target {_fmt_targets(filled)} FILLED before the cancel -- CHECK THE POSITION")
        if stuck:
            return Outcome(False, f"target cancel NOT confirmed ({_fmt_targets(stuck)}) -- CHECK ORDERS")
        if lost:
            return Outcome(False, f"target {listed} cancelled, but {lost}")
        # Filled in part, then cancelled: what's left is held, the stop cut
        # to match -- the caller reads the position fresh.
        part = [t for t in cancelled if num0(t.orderStatus.filled)]
        note = f" ({', '.join(f'{num0(t.orderStatus.filled):g} filled first' for t in part)})" if part else ""
        if replaced:
            note += f" (its stop went with it, placed again at {_fmt_prices(list(replaced.values()))})"
        return Outcome(True, f"target {listed} cancelled{note}", {"target_cancelled": listed})

    async def _find_stops(self, trade: TrackedTrade) -> tuple[list[Trade], str]:
        """The working stops protecting this position -- one, or several
        tranches -- re-read from IBKR every time: the trader may have moved
        them since the last look."""
        exit_side = "SELL" if trade.direction == "long" else "BUY"
        working = working_orders(
            await self.ib.reqAllOpenOrdersAsync(), trade.symbol, trade.account or ""
        )
        stops = protective_stops(working, exit_side)
        if not stops:
            return [], f"found no working {exit_side} stop"
        if not self.dry_run and (why := unbound_problem(stops)):
            return [], why
        return stops, ""

    async def _position_size(self, trade: TrackedTrade) -> float:
        return await fresh_position(self.ib, trade.symbol, trade.account or "")

    async def _whole_exit(self, trade: TrackedTrade, priority: str = ADAPTIVE_PRIORITY) -> Outcome:
        # The target first: everything after reads the position fresh, so
        # a part of it filled on the way is not sold twice.
        action = "SELL" if trade.direction == "long" else "BUY"
        dropped = await self.drop_targets(trade.symbol, trade.account or "", action)
        if dropped is not None and not dropped.ok:
            return Outcome(False, f"NOT exited: {dropped.text}")
        lead = f"{dropped.text}, " if dropped is not None else ""
        # Stops, then the position, fresh (see exit_shares): a tranche that
        # filled a moment ago would otherwise be sold again. One that fills
        # after this is caught as it is cancelled -- no exit goes out.
        stops, why = await self._find_stops(trade)
        qty = abs(await self._position_size(trade))
        if qty == 0:
            return Outcome(True, f"{lead}no position left -- the stop likely filled first")
        if not stops:
            return Outcome(False, f"{lead}NOT exited: {why}")
        extras = {
            "qty": qty,
            "stop_cancelled": o_aux(stops[0].order) if len(stops) == 1
            else [o_aux(t.order) for t in stops],
            "priority": priority,
        } | (dropped.extras if dropped is not None else {})
        order = exit_order(action, qty, trade.account or "", "ADN", priority=priority)
        out = await self._flatten(trade.symbol, stops, stops[0].contract, order, extras)
        out.text = lead + out.text
        return out


    async def exit_shares(
        self, trade: TrackedTrade, n: int, priority: str | None = None,
        order_type: str = "ADN", price: float | None = None,
    ) -> Outcome:
        """Sell `n` of the position -- one rule's share of it -- and keep the
        rest protected. The stop is cut first, by exactly the shares going:
        left whole, it would later sell more than is held and flip the
        position. The cut comes off the stop furthest from the price, the
        tranche least likely to fire. All of it, or nothing left beyond
        `n`: the whole exit."""
        long = trade.direction == "long"
        action = "SELL" if long else "BUY"
        before: dict[int, float] = {}  # stop's order id -> its size before any cut
        done: list[tuple[Trade, float]] = []  # cuts made: (stop, its new size; 0 = cancel)
        cut_text = ""
        tgt_text = ""

        # Cut, then look again with fresh reads, until the stops cover no
        # more than what the sale leaves. A tranche filling between the
        # reads and the cut would otherwise leave them covering shares no
        # longer held -- the stop could later sell more than held and flip
        # the position. Once it holds, a later stop fill keeps it holding:
        # it takes as many shares off the stops as off the position.
        #
        # Stops first, then the position: IBKR answers in order, so a fill
        # between the two reads shows in the position but may still count
        # in the stops -- which overstates the stops and only cuts more.
        # The other way round it would overstate the position: the danger.
        for _ in range(3):
            stops, why = await self._find_stops(trade)
            held = abs(await self._position_size(trade))
            if held == 0:
                restored = await self._uncut(done, before)
                return Outcome(True, "no position left -- the stop likely filled first"
                               + ("" if restored else "; stops NOT restored"))
            if n >= held:
                return await self._whole_exit(trade, priority or ADAPTIVE_PRIORITY)
            if n <= 0:
                return Outcome(True, "no shares in this rule's part -- nothing sold")
            if not stops:
                restored = await self._uncut(done, before)
                return Outcome(False, f"NOT sold: {why}"
                               + ("" if restored else " -- stops NOT restored, CHECK THE POSITION"))
            excess = sum(o_qty(t.order) for t in stops) - (held - n)
            if excess <= 0:
                break
            # Furthest from the price first: the lowest stop under a long.
            cuts: list[tuple[Trade, float]] = []
            for t in sorted(stops, key=lambda t: o_aux(t.order), reverse=not long):
                if excess <= 0:
                    break
                take = min(excess, o_qty(t.order))
                cuts.append((t, o_qty(t.order) - take))
                excess -= take
            for t, _q in cuts:
                before.setdefault(t.order.orderId, o_qty(t.order))
            cut_text = ", ".join(
                f"{o_qty(t.order):g}@{o_aux(t.order):.2f} -> {'cancel' if q == 0 else f'{q:g}'}"
                for t, q in cuts
            )
            if self.dry_run:
                tgt_text = self._target_cut_text(
                    await self._find_targets(trade.symbol, trade.account or "", action), held - n
                )
                exit = exit_order(action, n, trade.account or "", order_type, price, priority=priority)
                return Outcome(True, f"{self._tag()}cut stop {cut_text}{tgt_text}, then {describe_order(exit)}",
                               {"qty": n, "held": held})
            for t, q in cuts:
                if q == 0:
                    cancelled, filled, stuck = await self._cancel([t])
                    ok = bool(cancelled)
                    err = "filled first" if filled else "cancel not confirmed" if stuck else ""
                else:
                    ok, err = await self._modify(t, qty=q)
                    if not ok:
                        done.append((t, q))
                if not ok:
                    restored = await self._uncut(done, before)
                    return Outcome(
                        False,
                        f"stop cut NOT confirmed ({err or 'no answer'}); nothing sold"
                        + ("" if restored else " -- stops NOT restored, CHECK THE POSITION"),
                    )
                done.append((t, q))
        else:
            restored = await self._uncut(done, before)
            return Outcome(
                False,
                "position and stops kept changing; nothing sold"
                + ("" if restored else " -- stops NOT restored, CHECK THE POSITION"),
            )

        extras = {"qty": n, "held": held, "stops_before": _fmt_prices(stops), "priority": priority}
        exit = exit_order(action, n, trade.account or "", order_type, price, priority=priority)
        what = describe_order(exit)
        # The target. IBKR refuses a sale that, with the sell orders working,
        # comes to more than is held -- one-cancels-all or not: QNT,
        # 2026-12-07, stop 6 + target 6 + sale 3 on 9 held, refused in the
        # IRA. A size raised later isn't checked, so the stop and target
        # squeeze into what the sale leaves -- the stop all of it but one
        # share, the target that one -- and go back up once IBKR has the
        # sale: as one-cancels-all they never sell more than it leaves. With
        # one share left there's no room for both, and the target goes.
        targets = await self._find_targets(trade.symbol, trade.account or "", action)
        left = held - n
        squeeze = len(targets) == 1 and len(stops) == 1 and left >= 2
        stop_size = o_qty(stops[0].order)
        if squeeze:
            t = targets[0]
            tgt_text = (f", target {o_qty(t.order):g}@{o_lmt(t.order):.2f} -> {left:g}"
                        f" (stop {min(stop_size, left - 1):g} + target 1 while the sale goes in)")
        elif targets:
            tgt_text = f", target {_fmt_targets(targets)} cancelled"
        if self.dry_run:
            return Outcome(True, f"{self._tag()}{tgt_text.lstrip(', ')}{', then ' if tgt_text else ''}{what}", extras)
        if squeeze:
            for t, q in ((stops[0], left - 1), (targets[0], 1)):
                if o_qty(t.order) <= q:
                    continue
                before.setdefault(t.order.orderId, o_qty(t.order))
                ok, err = await self._modify(t, qty=q)
                if not ok:
                    restored = await self._uncut(done + [(t, q)], before)
                    return Outcome(
                        False,
                        f"squeeze for the sale NOT confirmed ({err or 'no answer'}); nothing sold"
                        + ("" if restored else " -- stops NOT restored, CHECK THE POSITION"),
                    )
                done.append((t, q))
        elif targets:
            cancelled, filled, stuck, replaced, lost = await self._cancel_targets(targets, stops)
            # The cuts were made on stops that may since have been placed
            # again: undoing them means the new orders.
            for old, new in replaced.items():
                done = [(new if t.order.orderId == old else t, q) for t, q in done]
                if old in before:
                    before[new.order.orderId] = before[old]
            if filled or stuck or lost:
                restored = await self._uncut(done, before)
                why = ("FILLED before the cancel" if filled else "cancel NOT confirmed" if stuck
                       else f"cancelled, but {lost}")
                return Outcome(
                    False,
                    f"target {why}; nothing sold"
                    + ("" if restored else " -- stops NOT restored") + " -- CHECK THE POSITION",
                )
            if replaced:
                tgt_text += f" (its stop went with it, placed again at {_fmt_prices(list(replaced.values()))})"
        if tgt_text:
            extras["target_cut"] = tgt_text.lstrip(", ")

        # The sale
        contract = copy.copy(stops[0].contract)
        contract.exchange = "SMART"
        sale = self.ib.placeOrder(contract, exit)
        await _wait_for(
            lambda: sale.orderStatus.status in _WORKING + ("Filled",) or sale.isDone()
        )
        if sale.orderStatus.status in _WORKING + ("Filled",):
            self._spawn(self._report_fill(trade.symbol, sale))
            if squeeze:
                tgt_text += await self._unsqueeze(stops[0], stop_size, targets[0], left)
            return Outcome(
                True,
                (f"stop cut {cut_text}{tgt_text}, {what} sent" if cut_text
                 else f"{tgt_text.lstrip(', ')}, {what} sent" if tgt_text else f"{what} sent"),
                extras | {"exit_order_id": sale.order.orderId},
            )
        if not sale.isDone():
            return Outcome(
                False,
                f"sale sent but NOT confirmed (status {sale.orderStatus.status}); "
                "stop already cut -- CHECK THE POSITION",
                extras,
            )
        # Refused: the stops go back to covering the whole position. What
        # IBKR had working at the refusal is kept first: MRNA, 2026-12-17,
        # the IRA refused stop 2 + target 1 + sale 2 on 5 held as a short,
        # though 4 + 1 + 2 on 7 went through, and the rule isn't known yet.
        errors = _errors_since(sale, 0)
        try:
            seen = working_orders(
                await self.ib.reqAllOpenOrdersAsync(), trade.symbol, trade.account or ""
            )
            extras["working_at_refusal"] = [_describe_one(t.order) for t in seen if t.order.action == action]
            extras["held_at_refusal"] = await self._position_size(trade)
        except Exception as e:  # a diagnostic: never in the way of the undo
            extras["working_at_refusal"] = f"not read: {e}"
        restored = await self._uncut(done, before)
        return Outcome(
            False,
            f"sale REFUSED ({'; '.join(errors) or sale.orderStatus.status}); "
            + ("stops restored" if restored else "stops NOT restored -- CHECK THE POSITION")
            + (f"; IBKR had working: {', '.join(w)}" if isinstance(w := extras["working_at_refusal"], list) else ""),
            extras,
        )

    async def _unsqueeze(self, stop: Trade, stop_size: float, target: Trade, left: float) -> str:
        """Stop and target back up after the sale: the stop first, it's the
        protection. Not where either has filled meanwhile -- the position
        is no longer what the sizes were worked out from."""
        if any(t.orderStatus.status not in _WORKING or getattr(t.orderStatus, "filled", 0)
               for t in (stop, target)):
            return " -- stop or target filled during the sale, NOT raised back: CHECK THE POSITION"
        failed = []
        for t, q, name in ((stop, stop_size, "stop"), (target, left, "target")):
            if o_qty(t.order) < q:
                ok, err = await self._modify(t, qty=q)
                if not ok:
                    failed.append(f"{name} still {o_qty(t.order):g}" + (f": {err}" if err else ""))
        return f" -- NOT raised back ({'; '.join(failed)}): CHECK ORDERS" if failed else ""

    @staticmethod
    def _target_cut_text(targets: list[Trade], keep: float) -> str:
        cut = [t for t in targets if o_qty(t.order) > keep]
        return "".join(
            f", target {o_qty(t.order):g}@{o_lmt(t.order):.2f} -> {keep:g}" for t in cut
        )

    async def _uncut(self, done: list[tuple[Trade, float]], before: dict[int, float]) -> bool:
        """Put the stops and targets `exit_shares` cut back to their old
        sizes. Only stops are ever cancelled outright. `done` may include
        a cut that read as failed: it can have gone through all the same,
        so anything whose size differs from before goes back."""
        ok = True
        for t, q in done:
            size = before[t.order.orderId]
            if q == 0:
                placed = await self._place_stop(t.contract, t.order, size, o_aux(t.order))
                ok &= await _wait_for(lambda p=placed: p.orderStatus.status in _WORKING)
            elif o_qty(t.order) != size:
                ok &= (await self._modify(t, qty=size))[0]
        return ok


class TrailExecutor(_OrderBase):
    async def move_stop_to_breakeven(self, trade: TrackedTrade) -> Outcome:
        """Every stop tranche still short of breakeven goes to breakeven."""
        stops, why = await self._find_stops(trade)
        if not stops:
            return Outcome(False, f"stop NOT moved: {why}")
        be = breakeven_price(trade)
        before = [o_aux(t.order) for t in stops]
        extras = {"stop_before": before[0] if len(before) == 1 else before, "breakeven": be}
        # Never loosen: a stop the trader already raised past entry stays.
        loose = [
            t for t in stops
            if (o_aux(t.order) < be if trade.direction == "long" else o_aux(t.order) > be)
        ]
        if not loose:
            return Outcome(
                True,
                f"{'stop' if len(stops) == 1 else 'stops'} already at or past breakeven "
                f"({_fmt_prices(stops)}) -- not moved",
                extras,
            )
        moving = ", ".join(f"{o_aux(t.order):.2f}" for t in loose)
        if self.dry_run:
            return Outcome(True, f"{self._tag()}move stop {moving} -> {be:.2f}", extras)

        failed = []
        for t in loose:
            current = o_aux(t.order)
            ok, errors = await self._modify(t, price=be)
            if not ok:
                failed.append(f"{current:.2f} (still {o_aux(t.order):.2f}{': ' + errors if errors else ''})")
        if not failed:
            return Outcome(True, f"stop moved {moving} -> {be:.2f}", extras)
        return Outcome(False, f"stop move to {be:.2f} NOT confirmed for {'; '.join(failed)}", extras)

    async def exit(self, trade: TrackedTrade, priority: str = ADAPTIVE_PRIORITY) -> Outcome:
        return await self._whole_exit(trade, priority)


class OrderDesk(_OrderBase):
    """The console's `enter`, `stop`, `cancel` and `exit`. The caller has
    already resolved the account, the position and the orders involved;
    this sends and confirms."""

    async def enter(
        self, contract: Contract, parent: Order, child: Order | None, target: Order | None = None
    ) -> tuple[Outcome, Trade | None, Trade | None]:
        what = describe_order(parent) + (
            f", stop {describe_order(child)}" if child else ""
        ) + (f", target {describe_order(target)}" if target else "")
        if self.dry_run:
            return Outcome(True, f"{self._tag()}send {what}"), None, None
        def settled(sent: list[Trade]) -> Callable[[], bool]:
            return lambda: all(t.orderStatus.status in _WORKING + ("Filled",) or t.isDone() for t in sent)

        pt, placed = self._send(contract, parent, child, target)
        await _wait_for(settled([pt] + placed))
        retried = ""
        if (
            target is not None and target.includeEarly
            and any(e.errorCode == EARLY_REFUSED for e in placed[0].log)
        ):
            # MP, 2026-12-22: a name that doesn't trade overnight at IBKR
            # refuses EARLY+GTC, the bracket with it. Once that entry is
            # dead for sure, the same bracket again, its target pre- and
            # after-market only.
            if not pt.isDone():
                self.ib.cancelOrder(pt.order)
            if await _wait_for(pt.isDone):
                target.includeEarly = False
                for o in (parent, child, target):
                    if o is not None:
                        o.orderId = o.parentId = 0
                pt, placed = self._send(contract, parent, child, target)
                retried = "; target resent without overnight -- not an overnight name at IBKR"
        ct = placed[-1] if child is not None else None
        tt = placed[0] if target is not None else None
        sent = [pt] + placed
        if retried:
            await _wait_for(settled(sent))
        extras = {"entry_order_id": pt.order.orderId}
        if ct is not None:
            extras["stop_order_id"] = ct.order.orderId
        if tt is not None:
            extras["target_order_id"] = tt.order.orderId
        errors = [e for t in sent for e in _errors_since(t, 0)]
        live = [t.orderStatus.status in _WORKING + ("Filled",) for t in sent]
        if all(live):
            note = f" ({'; '.join(errors)})" if errors else ""
            return Outcome(True, f"sent {what}{note}{retried}", extras), pt, ct
        if any(t.isDone() for t in sent):
            # a refused child takes the parent with it at IBKR; cancel the
            # parent too in case it didn't
            if not pt.isDone():
                self.ib.cancelOrder(pt.order)
            return Outcome(
                False,
                f"REFUSED: {'; '.join(errors) or ', '.join(t.orderStatus.status for t in sent)}",
                extras,
            ), None, None
        return Outcome(
            False,
            f"sent but NOT confirmed ({', '.join(t.orderStatus.status for t in sent)})"
            " -- CHECK ORDERS",
            extras,
        ), pt, ct

    def _send(
        self, contract: Contract, parent: Order, child: Order | None, target: Order | None
    ) -> tuple[Trade, list[Trade]]:
        """Place the entry and its children: the entry, then the target, then the stop."""
        children = [o for o in (target, child) if o is not None]
        if children:
            # Held back until the last child is sent, so the entry can't
            # fill without its stop attached. The stop goes last: it is the
            # one that must be there.
            parent.orderId = self.ib.client.getReqId()
            parent.transmit = False
            for o in children:
                o.parentId = parent.orderId
                o.transmit = False
            children[-1].transmit = True
        pt = self.ib.placeOrder(contract, parent)
        placed = [self.ib.placeOrder(contract, o) for o in children]
        return pt, placed

    async def set_stops(
        self, contract: Contract, account: str, exit_side: str,
        existing: list[Trade], tranches: list[tuple[int, float]],
    ) -> Outcome:
        """Make the working stops exactly `tranches` (size, price): existing
        orders are modified where they can be, surplus ones cancelled, the
        rest created GTC. Shrinking goes first, so the stops never add up to
        more shares than are held -- the IRA reads that as a short sale."""
        plan_existing = existing[: len(tranches)]
        surplus = existing[len(tranches):]
        to_create = tranches[len(existing):]
        mods = sorted(
            zip(plan_existing, tranches[: len(plan_existing)], strict=True),
            key=lambda pair: pair[1][0] - o_qty(pair[0].order),
        )
        target = ", ".join(f"{q:g}@{p:.2f}" for q, p in tranches)
        before = _fmt_prices(existing) or "none"
        extras = {"before": before, "after": target}
        if self.dry_run:
            return Outcome(True, f"{self._tag()}set stops {before} -> {target}", extras)

        problems = []
        if surplus:
            _, filled, stuck = await self._cancel(surplus)
            if filled or stuck:
                problems.append(f"cancel of {_fmt_prices(filled + stuck)} not confirmed")
        for t, (qty, price) in mods:
            if o_qty(t.order) == qty and abs(o_aux(t.order) - price) < 1e-9:
                continue
            ok, errors = await self._modify(t, price=price, qty=qty)
            if not ok:
                problems.append(
                    f"modify to {qty:g}@{price:.2f} NOT confirmed"
                    f" (still {o_qty(t.order):g}@{o_aux(t.order):.2f}"
                    + (f": {errors}" if errors else "") + ")"
                )
        template = existing[0].order if existing else Order(
            action=exit_side, tif="GTC", account=account
        )
        created = [await self._place_stop(contract, template, q, p) for q, p in to_create]
        if created:
            await _wait_for(lambda: all(t.orderStatus.status in _WORKING or t.isDone() for t in created))
            for t in created:
                if t.orderStatus.status not in _WORKING:
                    problems.append(
                        f"new stop {o_qty(t.order):g}@{o_aux(t.order):.2f} NOT working"
                        f" ({'; '.join(_errors_since(t, 0)) or t.orderStatus.status})"
                    )
        if problems:
            return Outcome(False, f"stops {before} -> {target}: {'; '.join(problems)} -- CHECK ORDERS", extras)
        return Outcome(True, f"stops {before} -> {target}", extras)

    async def move_targets(self, targets: list[Trade], price: float) -> Outcome:
        before = _fmt_targets(targets)
        extras = {"before": before, "after": price}
        if self.dry_run:
            return Outcome(True, f"{self._tag()}move target {before} -> {price:.2f}", extras)
        failed = []
        for t in targets:
            if abs(o_lmt(t.order) - price) < 1e-9:
                continue
            ok, errors = await self._modify(t, lmt=price)
            if not ok:
                failed.append(f"still {o_lmt(t.order):.2f}" + (f": {errors}" if errors else ""))
        if failed:
            return Outcome(False, f"target move {before} -> {price:.2f} NOT confirmed ({'; '.join(failed)})", extras)
        return Outcome(True, f"target {before} -> {price:.2f}", extras)

    async def cancel(self, trades: list[Trade]) -> Outcome:
        listed = "; ".join(describe_order(t.order) for t in trades)
        if self.dry_run:
            return Outcome(True, f"{self._tag()}cancel {listed}")
        cancelled, filled, stuck = await self._cancel(trades)
        parts = []
        if cancelled:
            parts.append(f"cancelled {'; '.join(describe_order(t.order) for t in cancelled)}")
        if filled:
            parts.append(f"FILLED before the cancel: {'; '.join(describe_order(t.order) for t in filled)}")
        if stuck:
            parts.append(f"cancel NOT confirmed: {'; '.join(describe_order(t.order) for t in stuck)}")
        return Outcome(not (filled or stuck), "; ".join(parts))

    async def exit(
        self, symbol: str, contract: Contract, stops: list[Trade], order: Order
    ) -> Outcome:
        extras = {
            "qty": o_qty(order),
            "stops_cancelled": [o_aux(t.order) for t in stops],
            "order": describe_order(order),
        }
        return await self._flatten(symbol, stops, contract, order, extras)
