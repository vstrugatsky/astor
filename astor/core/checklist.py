"""Trader's Mate, part one: the checklist run before an entry.

The trader trades alone and enters on impulse, warning signs or not. The
checklist puts four of them in front of every entry -- shown above
buy/sell's `send?` and on demand with `check SYM l|s` -- for the ticker and
for the ETF it trades with. A long wants each of them true; a short, each
reversed:

    1. up from the open
    2. above AVWAP
    3. above the 50-day moving average
    4. above the 200-day moving average

Each item passes, fails, or can't be judged (n/a): no open or AVWAP before
9:30, too few daily closes for an MA on a recent listing. The score counts
only what was judged -- "6/8", or "5/7" with one n/a. It is shown, never
enforced: the trader's call, 2026-12-18.

The ticker -> ETF map is a second column in universe.txt ("NVDA SMH"). A
line without one is fine, and warm-cache reads the ETF as one more symbol
to warm, so its daily closes are cached for the MAs.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

MAS = (50, 200)


@dataclass(frozen=True)
class Item:
    name: str  # "open", "avwap", "50ma", "200ma"
    ok: bool | None  # None: can't be judged
    level: float | None  # what the price was judged against


@dataclass(frozen=True)
class Snapshot:
    """What a symbol's checklist is judged from. `price` is the last 1-min
    close, or the prior close before the open; `closes` the daily closes
    before today, oldest first."""

    symbol: str
    price: float | None
    session_open: float | None = None
    avwap: float | None = None
    closes: Sequence[float] = ()


@dataclass(frozen=True)
class Checklist:
    symbol: str
    direction: str  # "long" | "short"
    items: list[Item]
    etf: str | None = None
    etf_items: list[Item] = field(default_factory=list)
    etf_problem: str = ""  # why there are no ETF items, if there aren't
    price: float | None = None  # the ticker's, as judged

    @property
    def all_items(self) -> list[Item]:
        return self.items + self.etf_items

    @property
    def passed(self) -> int:
        return sum(1 for i in self.all_items if i.ok)

    @property
    def judged(self) -> int:
        return sum(1 for i in self.all_items if i.ok is not None)


def moving_average(closes: Sequence[float], n: int, price: float) -> float | None:
    """The n-day MA with today's price as its last close -- the one
    `alert SYM > ma50` uses -- or None with fewer than n-1 prior closes."""
    prior = list(closes)[-(n - 1):]
    if len(prior) < n - 1:
        return None
    return (sum(prior) + price) / n


def evaluate(snap: Snapshot, direction: str) -> list[Item]:
    long = direction == "long"

    def judge(name: str, level: float | None) -> Item:
        if snap.price is None or level is None:
            return Item(name, None, level)
        # Level with it is not past it: neither up nor down.
        return Item(name, snap.price > level if long else snap.price < level, level)

    items = [judge("open", snap.session_open), judge("avwap", snap.avwap)]
    for n in MAS:
        ma = moving_average(snap.closes, n, snap.price) if snap.price is not None else None
        items.append(judge(f"{n}ma", ma))
    return items


def build(
    direction: str, snap: Snapshot, etf: str | None = None, etf_snap: Snapshot | None = None,
    etf_problem: str = "",
) -> Checklist:
    return Checklist(
        snap.symbol, direction, evaluate(snap, direction), etf,
        evaluate(etf_snap, direction) if etf_snap is not None else [], etf_problem, snap.price,
    )


# -- the lines ----------------------------------------------------------------

_GREEN, _RED, _GREY, _BOLD, _RESET = "\033[32m", "\033[31m", "\033[90m", "\033[1m", "\033[0m"

_WORDS = {
    # name: (long's pass, long's fail) -- a short's are swapped
    "open": ("up from open", "down from open"),
    "avwap": ("above AVWAP", "below AVWAP"),
    "50ma": ("above 50MA", "below 50MA"),
    "200ma": ("above 200MA", "below 200MA"),
}


def _item_text(item: Item, direction: str) -> str:
    up, down = _WORDS[item.name]
    level = f" {item.level:.2f}" if item.level is not None else ""
    if item.ok is None:
        what = up.split()[-1] if item.name != "open" else "open"
        return f"{_GREY}- {what} n/a{_RESET}"
    # The words say where the price is, so a short's pass reads "below".
    above = item.ok == (direction == "long")
    words = up if above else down
    return f"{_GREEN if item.ok else _RED}{'✓' if item.ok else '✗'} {words}{level}{_RESET}"


def lines(c: Checklist) -> list[str]:
    width = max(len(c.symbol), len(c.etf or ""))
    out = [
        f"{_BOLD}CHECK {c.symbol} {c.direction}  {c.passed}/{c.judged}{_RESET}",
        f"  {c.symbol:<{width}}  " + "   ".join(_item_text(i, c.direction) for i in c.items),
    ]
    if c.etf_items:
        out.append(f"  {c.etf:<{width}}  " + "   ".join(_item_text(i, c.direction) for i in c.etf_items))
    elif c.etf_problem:
        out.append(f"  {_RED}{c.etf_problem}{_RESET}")
    return out


def record(c: Checklist) -> dict:
    """The checklist as the store keeps it, for later: did low scores do
    worse?"""
    return {
        "etf": c.etf,
        "passed": c.passed,
        "judged": c.judged,
        "items": {i.name: i.ok for i in c.items},
        "etf_items": {i.name: i.ok for i in c.etf_items},
        "levels": {i.name: i.level for i in c.items},
        "etf_problem": c.etf_problem or None,
    }


# -- universe.txt's ETF column ---------------------------------------------------

_SYM = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")


def parse_etfs(text: str) -> dict[str, str]:
    """{ticker: ETF} from universe.txt: 'NVDA SMH' maps, 'NVDA' alone
    doesn't. Comments and blank lines skipped."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        words = line.split("#", 1)[0].replace(",", " ").split()
        if len(words) >= 2:
            out[words[0].upper()] = words[1].upper()
    return out


def set_etf(text: str, symbol: str, etf: str) -> str:
    """universe.txt with `symbol` mapped to `etf`: its line rewritten, or
    added at the end when it has none. Everything else as it was."""
    symbol, etf = symbol.upper(), etf.upper()
    out, found = [], False
    for line in text.splitlines():
        body, hash_, comment = line.partition("#")
        words = body.replace(",", " ").split()
        if words and words[0].upper() == symbol and not found:
            found = True
            line = f"{symbol} {etf}" + (f"  #{comment}" if hash_ else "")
        out.append(line)
    if not found:
        out.append(f"{symbol} {etf}")
    return "\n".join(out) + "\n"


def valid_symbol(s: str) -> bool:
    return bool(_SYM.match(s.upper()))


def read_etfs(path: Path) -> dict[str, str]:
    try:
        return parse_etfs(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
