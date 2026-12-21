"""ib_async 3 reads quantities, prices and money as Decimal, None when IBKR
sent no value; astor's arithmetic is all float. These convert at the edge:
what astor reads from IBKR goes through `num` (or the order accessors), and
what it writes into an order that is already built goes through `dec`.
Building an Order needs neither: its constructor converts a float itself.
"""

from __future__ import annotations

import dataclasses
from decimal import Decimal
from typing import Any


def num(x: Any, default: float | None = None) -> float | None:
    """A Decimal (or anything numeric) as a float; None as `default`."""
    return default if x is None else float(x)


def num0(x: Any) -> float:
    """As `num`, with no value read as 0: a fill, a position, a quantity."""
    return 0.0 if x is None else float(x)


def dec(x: float | int | None) -> Decimal | None:
    """A float for an order field set after the order is built, through its
    printed form as ib_async's constructor does, so 34.0 goes as 34 and
    131.84 as 131.84."""
    if x is None:
        return None
    if isinstance(x, float) and x.is_integer():
        x = int(x)
    return Decimal(str(x))


def o_qty(order: Any) -> float:
    return num0(order.totalQuantity)


def o_aux(order: Any) -> float | None:
    """A stop's trigger price."""
    return num(order.auxPrice)


def o_lmt(order: Any) -> float | None:
    return num(order.lmtPrice)


def float_bars(bars: Any) -> list:
    """Historical bars with float prices and volume, as 2.x gave them: the
    cache's JSON can't hold a Decimal, and ADR and ADV are float sums."""
    return [
        dataclasses.replace(
            b,
            open=num0(b.open), high=num0(b.high), low=num0(b.low), close=num0(b.close),
            volume=num0(b.volume), average=num(b.average),
        )
        for b in bars or []
    ]
