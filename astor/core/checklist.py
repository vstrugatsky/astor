"""Trader's Mate, part one: the checklist run before an entry.

The trader trades alone and enters on impulse, warning signs or not. The
checklist puts them in front of every entry -- shown above buy/sell's
`send?` and on demand with `check SYM l|s` -- for the ticker and for the
ETF it trades with. Where the price is against three levels, a short's
reversed:

    1. above AVWAP -- scored for a short only, the ticker's only
    2. above the 50-day moving average -- shown, never scored
    3. above the 200-day moving average -- shown, never scored

The year's trades, re-tested 2026-12-23: longs above each of the three
won less often than longs below (above the 200MA 25%, below it 42%), so
for a long they're context, not points; a short below AVWAP won 72%,
above it 33% -- 42 shorts, few, but the one item that held. The ETF's
AVWAP isn't scored either way: its edge reversed in November 2026, noise
(2026-12-20). "Up from
the open" was a fourth until then: longs above the open won 27%, below
it 35%, in both halves.

A long gets two more, the ticker's alone, under IN PLAY:

    - RVOL at or over the AVT setups' floor for the name's ADV (1.15,
      1.3 or 1.5 -- grading.rvol_threshold): under it, longs won 25%,
      over it 34%, and before 10:30 lost 20R on 34 trades
    - under 5% above the open: longs 5%+ above it won 2 of 22

Each item passes, fails, or can't be judged (n/a): no AVWAP before 9:30,
too few daily closes for an MA on a recent listing. The score counts
only what was judged -- "4/6", or "3/5" with one n/a. It is shown, never
enforced: the trader's call, 2026-12-18.

Last night's sleep, from tickers.txt, is one more item: 7 or more passes,
under 6 fails, and in between counts half -- "5.5/7". The year's trades
said it matters: sleep 4 or less won 16% of the time, 6 or more 39%
(2026-12-20). Without a score in the file it isn't judged.

Liquidity is another, the ticker's alone: more than $30M a day and more
than 1M shares a day passes, one of the two counts half, neither fails.
Names under either line won 24% of the time and lost 43R over the year;
the rest won 37% (2026-12-22). Both are averages over astor's ADR
window, 14 sessions (the backtest's were 20), in the consolidated tape's terms: IBKR's daily volume runs about a fifth under
it, so IBKR's figure is raised to match the backtest's. Shares come from
the dollar figure over the average close -- the daily bars astor keeps
carry no share volume. Without daily bars it isn't judged.

The minute of the entry is one more: before 9:55 ET it fails (0), from
9:55 to the close it passes (+1). It cost a point until 2026-12-28. The year's entries in the
first 25 minutes won 31% and lost 27R, both halves of the year, and only
3 of 80 made 2R; from 9:55 came the runners (2026-12-23). Outside the
regular session it isn't judged -- the backtest had no entries there.

A long on an ADR (IBKR's stockType, VNET, XPEV, BABA) gets a note under
"not scored": the year's 52 ADR longs won 37% but lost 13R, both halves,
and only one made 3R -- 7% of common-stock longs did, the runners the
year's R came from (2026-12-28). Unscored until there are more of them.

The ticker -> ETF map is a second column in universe.txt ("NVDA SMH"). A
line without one is fine, and warm-cache reads the ETF as one more symbol
to warm, so its daily closes are cached for the MAs.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path

MAS = (50, 200)
SLEEP_PASS, SLEEP_FAIL = 7.0, 6.0  # from SLEEP_PASS up passes, under SLEEP_FAIL fails
LIQUID_DOLLARS, LIQUID_SHARES = 30e6, 1e6  # a day, over each passes
IBKR_VOLUME = 0.8  # IBKR's daily volume against the consolidated tape's
LIQUIDITY_SESSIONS = 14  # astor.drivers.replay's ADR_SESSIONS, which ADV uses
EXTENDED_PCT = 5.0  # a long this far above the open, or more, lost
OPEN, EARLY_UNTIL, CLOSE = time(9, 30), time(9, 55), time(16, 0)  # ET; entries before EARLY_UNTIL lost


@dataclass(frozen=True)
class Item:
    name: str  # "avwap", "50ma", "200ma"; a long's "rvol", "open5"
    ok: bool | None  # None: can't be judged
    level: float | None  # what the price was judged against (rvol: its floor)
    scored: bool = True  # False: shown for context, not in the score
    value: float | None = None  # rvol: the RVOL; open5: % from the open


@dataclass(frozen=True)
class Liquidity:
    """A day's average volume, in the consolidated tape's terms."""

    dollars: float
    shares: float

    @property
    def points(self) -> float:
        return (self.dollars > LIQUID_DOLLARS) / 2 + (self.shares > LIQUID_SHARES) / 2


def liquidity(adv: float, closes: Sequence[float]) -> Liquidity | None:
    """From IBKR's dollar ADV (14 sessions) and the daily closes, None
    without either."""
    recent = [c for c in list(closes)[-LIQUIDITY_SESSIONS:] if c > 0]
    if not adv or adv <= 0 or not recent:
        return None
    dollars = adv / IBKR_VOLUME
    return Liquidity(dollars, dollars / (sum(recent) / len(recent)))


@dataclass(frozen=True)
class Snapshot:
    """What a symbol's checklist is judged from. `price` is the last 1-min
    close, or the prior close before the open; `closes` the daily closes
    before today, oldest first."""

    symbol: str
    price: float | None
    avwap: float | None = None
    closes: Sequence[float] = ()
    liquidity: Liquidity | None = None
    day_range: float | None = None  # ADR(1) so far, for the re-entry signal
    session_open: float | None = None  # the first RTH bar's open
    rvol: float | None = None  # the day so far, astor's (indicators.compute_rvol)
    rvol_floor: float | None = None  # the AVT setups' for this ADV


@dataclass(frozen=True)
class Checklist:
    symbol: str
    direction: str  # "long" | "short"
    items: list[Item]
    etf: str | None = None
    etf_items: list[Item] = field(default_factory=list)
    etf_problem: str = ""  # why there are no ETF items, if there aren't
    price: float | None = None  # the ticker's, as judged
    sleep: float | None = None  # last night's, None when not given
    liquidity: Liquidity | None = None  # the ticker's; None when not known
    at: time | None = None  # the entry's minute, ET; None when not given
    move_items: list[Item] = field(default_factory=list)  # a long's IN PLAY: rvol, open5
    adr: bool | None = None  # a long's ticker is an ADR; None when not known, or a short

    @property
    def all_items(self) -> list[Item]:
        return [i for i in self.items + self.etf_items + self.move_items if i.scored]

    @property
    def sleep_points(self) -> float | None:
        return sleep_points(self.sleep)

    @property
    def entry_points(self) -> float | None:
        return entry_points(self.at)

    @property
    def passed(self) -> float:
        liquid = self.liquidity.points if self.liquidity is not None else 0
        return (sum(1 for i in self.all_items if i.ok) + (self.sleep_points or 0) + liquid
                + (self.entry_points or 0))

    @property
    def judged(self) -> int:
        return (
            sum(1 for i in self.all_items if i.ok is not None)
            + (self.sleep is not None) + (self.liquidity is not None)
            + (self.entry_points is not None)
        )

    @property
    def score(self) -> str:
        return f"{self.passed:g}/{self.judged}"


def sleep_points(sleep: float | None) -> float | None:
    if sleep is None:
        return None
    return 1.0 if sleep >= SLEEP_PASS else 0.0 if sleep < SLEEP_FAIL else 0.5


def entry_points(at: time | None) -> float | None:
    """0 before 9:55 ET, +1 from then to the close, None outside it."""
    if at is None or not OPEN <= at < CLOSE:
        return None
    return 0.0 if at < EARLY_UNTIL else 1.0


def moving_average(closes: Sequence[float], n: int, price: float) -> float | None:
    """The n-day MA with today's price as its last close -- the one
    `alert SYM > ma50` uses -- or None with fewer than n-1 prior closes."""
    prior = list(closes)[-(n - 1):]
    if len(prior) < n - 1:
        return None
    return (sum(prior) + price) / n


def evaluate(snap: Snapshot, direction: str, etf: bool = False) -> list[Item]:
    """The three levels; `etf`: the ETF's row, none of it scored."""
    long = direction == "long"

    def judge(name: str, level: float | None, scored: bool) -> Item:
        if snap.price is None or level is None:
            return Item(name, None, level, scored)
        # Level with it is not past it: neither up nor down.
        return Item(name, snap.price > level if long else snap.price < level, level, scored)

    items = [judge("avwap", snap.avwap, not long and not etf)]
    for n in MAS:
        ma = moving_average(snap.closes, n, snap.price) if snap.price is not None else None
        items.append(judge(f"{n}ma", ma, False))
    return items


def in_play(snap: Snapshot) -> list[Item]:
    """A long's two: RVOL at the AVT floor, and under 5% above the open.
    Neither before the open."""
    if snap.rvol is None or snap.rvol_floor is None:
        rvol = Item("rvol", None, snap.rvol_floor)
    else:
        rvol = Item("rvol", snap.rvol >= snap.rvol_floor, snap.rvol_floor, value=snap.rvol)
    if snap.price is None or not snap.session_open:
        open5 = Item("open5", None, snap.session_open)
    else:
        pct = (snap.price / snap.session_open - 1) * 100
        open5 = Item("open5", round(pct, 6) < EXTENDED_PCT, snap.session_open, value=pct)
    return [rvol, open5]


def build(
    direction: str, snap: Snapshot, etf: str | None = None, etf_snap: Snapshot | None = None,
    etf_problem: str = "", sleep: float | None = None, at: time | None = None,
    adr: bool | None = None,
) -> Checklist:
    return Checklist(
        snap.symbol, direction, evaluate(snap, direction), etf,
        evaluate(etf_snap, direction, etf=True) if etf_snap is not None else [], etf_problem, snap.price,
        sleep, snap.liquidity, at, in_play(snap) if direction == "long" else [],
        adr if direction == "long" else None,
    )


# -- the lines ----------------------------------------------------------------

_GREEN, _RED, _YELLOW, _GREY, _BOLD, _RESET = (
    "\033[32m", "\033[31m", "\033[33m", "\033[90m", "\033[1m", "\033[0m"
)

_WORDS = {
    # name: (long's pass, long's fail) -- a short's are swapped
    "avwap": ("above AVWAP", "below AVWAP"),
    "50ma": ("above 50MA", "below 50MA"),
    "200ma": ("above 200MA", "below 200MA"),
}


def _context_cell(item: Item, direction: str) -> str:
    """One level in the context rows: where the price is, no price, the
    word green when it's the direction's side and red when it isn't --
    padded so AVWAP, 50MA and 200MA line up from row to row."""
    up, down = _WORDS[item.name]
    width = max(len(up), len(down))
    if item.ok is None:
        text = f"{up.split()[-1]} n/a"
        return f"{_GREY}{text}{_RESET}" + " " * (width - len(text))
    above = item.ok == (direction == "long")
    word, label = (up if above else down).split()
    return f"{_GREEN if item.ok else _RED}{word}{_RESET} {label}" + " " * (width - len(word) - 1 - len(label))


_LABEL = 10  # the label column's width: "ENTRY TIME"


def _check(ok: bool | float | None, label: str, text: str) -> str:
    """One scored line, its mark in the first column: ✓ passed, ✗ failed,
    ~ half (sleep 6-7), - n/a."""
    if ok is None:
        return f"{_GREY}- {label:<{_LABEL}}  {text}{_RESET}"
    color, mark = (_YELLOW, "~") if ok == 0.5 else (_GREEN, "✓") if ok else (_RED, "✗")
    return f"{color}{mark} {_BOLD}{label:<{_LABEL}}{_RESET}{color}  {text}{_RESET}"


def _level_check(item: Item, direction: str) -> str:
    up, down = _WORDS[item.name]
    label = up.split()[-1]
    if item.ok is None:
        return _check(None, label, "n/a")
    above = item.ok == (direction == "long")
    return _check(item.ok, label, f"{(up if above else down).split()[0]} {item.level:.2f}")


def _move_check(item: Item) -> str:
    if item.name == "rvol":
        if item.ok is None:
            return _check(None, "RVOL", "n/a")
        assert item.value is not None and item.level is not None
        if item.ok:
            return _check(True, "RVOL", f"{item.value:.2f}, over {item.level:g}")
        return _check(False, "RVOL", f"{item.value:.2f}, under {item.level:g}: low-RVOL longs won 25%")
    if item.ok is None:
        return _check(None, "FROM OPEN", "n/a")
    assert item.value is not None
    if item.ok:
        return _check(True, "FROM OPEN", f"{item.value:+.1f}%, under {EXTENDED_PCT:g}%")
    return _check(False, "FROM OPEN", f"{item.value:+.1f}%: longs {EXTENDED_PCT:g}%+ above the open won 2 of 22")


def _sleep_check(sleep: float | None) -> str:
    points = sleep_points(sleep)
    return _check(None, "SLEEP", "n/a") if points is None else _check(points, "SLEEP", f"slept {sleep:g}")


def _volume(x: float) -> str:
    return f"{x / 1e9:.1f}B" if x >= 1e9 else f"{x / 1e6:.1f}M" if x >= 1e6 else f"{x / 1e3:.0f}k"


def _liquidity_check(liq: Liquidity | None) -> str:
    """One line, like sleep's: ✓ both over, ~ one of the two, ✗ neither."""
    if liq is None:
        return _check(None, "LIQUIDITY", "n/a: no daily bars")
    text = f"${_volume(liq.dollars)} and {_volume(liq.shares)} shares a day"
    if liq.points < 1:
        thin = [w for w, ok in (("$30M", liq.dollars > LIQUID_DOLLARS), ("1M shares", liq.shares > LIQUID_SHARES))
                if not ok]
        text += f" -- under {' and '.join(thin)}: thin names won 24%"
    return _check(liq.points, "LIQUIDITY", text)


def _entry_check(at: time | None) -> str:
    points = entry_points(at)
    if points is None:
        return _check(None, "ENTRY TIME", "n/a: outside 9:30-16:00 ET")
    if not points:
        return _check(False, "ENTRY TIME", f"{at:%H:%M} ET, before 9:55: the first 25 minutes won 31%"
                                           " and lost 27R this year")
    return _check(True, "ENTRY TIME", f"{at:%H:%M} ET, from 9:55 on")


def sleep_briefing(sleep: float) -> str:
    """The session's first word on last night's sleep. The year's trades
    (2026-12-20 backtest): 39% won on 6 or more, 16% on 4 or less."""
    points = sleep_points(sleep)
    if points == 1.0:
        return f"{_BOLD}{_GREEN}Slept {sleep:g} -- rested. Trade the plan: on 6 or more your trades won 39%.{_RESET}"
    if points == 0.5:
        return (f"{_BOLD}{_YELLOW}Slept {sleep:g} -- a bit short. Take only the clean setups"
                f" and mind the day's red lines.{_RESET}")
    return (f"{_BOLD}{_RED}Slept {sleep:g} -- under 6. Short nights cost you: on 4 or less your trades"
            f" won 16%, against 39% on 6 or more. Size down, trade less, or sit the morning out.{_RESET}")


def lines(c: Checklist) -> list[str]:
    """What counts first, one check a line, marks in one column; then the
    context: the levels that aren't scored, the ETF's row among them."""
    width = max(len(c.symbol), len(c.etf or ""))

    def row(symbol: str, items: list[Item]) -> str:
        return (f"    {symbol:<{width}}  " + "   ".join(_context_cell(i, c.direction) for i in items)).rstrip()

    out = [f"{_BOLD}CHECK {c.symbol} {c.direction}  {c.score}{_RESET}", _sleep_check(c.sleep)]
    out += [_level_check(i, c.direction) for i in c.items if i.scored]
    out += [_move_check(i) for i in c.move_items]
    out.append(_liquidity_check(c.liquidity))
    out.append(_entry_check(c.at))
    # The ticker's row has all three, a short's scored AVWAP too, so it
    # lines up with the ETF's under it
    out.append(f"  {_GREY}not scored:{_RESET}")
    out.append(row(c.symbol, c.items))
    if c.etf_items:
        out.append(row(c.etf or "", c.etf_items))
    elif c.etf_problem:
        out.append(f"    {_RED}{c.etf_problem}{_RESET}")
    if c.adr:
        out.append(f"    {_YELLOW}ADR: ADR longs won 37% and lost 13R this year; 1 of 52 made 3R{_RESET}")
    return out


def record(c: Checklist) -> dict:
    """The checklist as the store keeps it, for later: did low scores do
    worse?"""
    return {
        "etf": c.etf,
        "passed": c.passed,
        "judged": c.judged,
        "sleep": c.sleep,
        "liquidity": None if c.liquidity is None else {
            "dollars": round(c.liquidity.dollars), "shares": round(c.liquidity.shares),
            "points": c.liquidity.points,
        },
        "at": c.at.strftime("%H:%M") if c.at is not None else None,
        "entry_points": c.entry_points,
        "items": {i.name: i.ok for i in c.items},
        "scored": [i.name for i in c.items if i.scored],
        "move_items": {i.name: i.ok for i in c.move_items},
        "rvol": next((i.value for i in c.move_items if i.name == "rvol"), None),
        "from_open_pct": next((i.value for i in c.move_items if i.name == "open5"), None),
        "etf_items": {i.name: i.ok for i in c.etf_items},
        "levels": {i.name: i.level for i in c.items},
        "etf_problem": c.etf_problem or None,
        "adr": c.adr,
    }


# -- universe.txt's ETF column ---------------------------------------------------

_SYM = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")


def ib_symbol(s: str) -> str:
    """IBKR's spelling: a class share's dot is a space ('MOG.A' -> 'MOG A'),
    as watch has it. universe.txt keeps the dot, one word per column."""
    return s.upper().replace(".", " ")


def parse_etfs(text: str) -> dict[str, str]:
    """{ticker: ETF} from universe.txt: 'NVDA SMH' maps, 'NVDA' alone
    doesn't. Comments and blank lines skipped."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        words = line.split("#", 1)[0].replace(",", " ").split()
        if len(words) >= 2:
            out[ib_symbol(words[0])] = ib_symbol(words[1])
    return out


def set_etf(text: str, symbol: str, etf: str) -> str:
    """universe.txt with `symbol` mapped to `etf`: its line rewritten, or
    added when it has none; every line's ETF lowercase (easier to read),
    and the symbol lines sorted alphabetically.
    Lines without a symbol (comments, blanks) go first, in their order;
    a line's own comment stays with it."""
    symbol, etf = ib_symbol(symbol).replace(" ", "."), ib_symbol(etf).replace(" ", ".")
    head, lines, found = [], [], False
    for line in text.splitlines():
        body, hash_, comment = line.partition("#")
        words = body.replace(",", " ").split()
        if not words:
            head.append(line)
            continue
        if ib_symbol(words[0]) == ib_symbol(symbol) and not found:
            found = True
            words = [symbol, etf]
        if len(words) >= 2:
            line = " ".join([words[0], words[1].lower(), *words[2:]]) + (f"  #{comment}" if hash_ else "")
        lines.append((words[0].upper(), line))
    if not found:
        lines.append((symbol, f"{symbol} {etf.lower()}"))
    lines.sort(key=lambda kv: kv[0])  # stable: a repeated symbol keeps its order
    return "\n".join(head + [line for _, line in lines]) + "\n"


def valid_symbol(s: str) -> bool:
    return bool(_SYM.match(s.upper().replace(" ", ".")))


def read_etfs(path: Path) -> dict[str, str]:
    try:
        return parse_etfs(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


# -- which ETF: `correl SYM ETF1,ETF2` ------------------------------------------

CORREL_MIN_DAYS = 20  # fewer common daily returns than this: no coefficient


def daily_returns(closes: Sequence[float]) -> list[float]:
    return [b / a - 1 for a, b in zip(closes, closes[1:], strict=False)]


def correlation(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Pearson's r, or None when either series is flat."""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / (sxx * syy) ** 0.5 if sxx and syy else None


@dataclass(frozen=True)
class Correl:
    candidate: str
    r: float | None
    days: int  # daily returns in common
    older: float | None = None  # r over the older half of those days
    recent: float | None = None  # and over the recent half


def correlations(
    closes: dict[str, Sequence[float]], symbol: str, candidates: Sequence[str]
) -> list[Correl]:
    """Each candidate's correlation with the ticker's daily returns, best
    first -- returns, not prices, or any two things that went up would
    correlate. Closes carry no dates, so the two series are lined up from
    the latest close back, over as many days as both have.

    The same r over each half of those days, too: a real relationship
    holds in both, one shared event (an outage, earnings the same week)
    shows in one."""
    mine = daily_returns(closes.get(symbol, ()))

    def r_over(xs: list[float], ys: list[float]) -> float | None:
        return correlation(xs, ys) if len(xs) >= CORREL_MIN_DAYS else None

    out = []
    for c in candidates:
        theirs = daily_returns(closes.get(c, ()))
        n = min(len(mine), len(theirs))
        xs, ys = (mine[-n:], theirs[-n:]) if n else ([], [])
        h = n // 2
        out.append(Correl(c, r_over(xs, ys), n, r_over(xs[:h], ys[:h]), r_over(xs[h:], ys[h:])))
    return sorted(out, key=lambda k: (k.r is None, -(k.r or 0)))


def correl_lines(symbol: str, results: list[Correl], mapped: str | None) -> list[str]:
    width = max(len(k.candidate) for k in results)

    def half(r: float | None) -> str:
        return f"{r:+.2f}" if r is not None else "  n/a"

    out = [
        f"{_BOLD}CORREL {symbol}{_RESET}  daily returns" + (f"; its ETF now: {mapped}" if mapped else ""),
        f"  {'':<{width}}    all   older  recent",
    ]
    for k in results:
        if k.r is None:
            why = "no daily closes" if k.days == 0 else f"only {k.days} days in common"
            out.append(f"  {k.candidate:<{width}}  {_GREY}n/a ({why}){_RESET}")
        else:
            out.append(
                f"  {k.candidate:<{width}}  {k.r:+.2f}   {half(k.older)}   {half(k.recent)}"
                f"  {_GREY}{k.days} days{_RESET}"
            )
    return out
