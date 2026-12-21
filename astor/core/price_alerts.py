"""Price alerts the trader sets in the live console -- `alert NVDA > 150` --
with no IBKR in it, so every rule here is testable on hand-built input.

    alert SYM > PRICE | < PRICE     a 1-min close past a price
    alert SYM > avwap | < avwap     ... past today's AVWAP
    alert SYM > ma50 | < ma20       ... past an N-day moving average, ma2 to ma200 (50ma too)
    alert SYM > pdh | < pdl         ... past the prior day's high or low (either way: > pdl too)
    alert SYM g2r | r2g             green to red / red to green on the day
    alert SYM < pdc | > pdc         the same, said as the prior day's close
    alert SYM s | l                 a bias, short or long: see below
    alert SYM s, < 345, < ma50      several at once, ', ' between

Each fires on the close that crosses: a close on the condition's side after
one at least 0.05 ADR(14) on the other side. The level is the trader's
support or resistance, so the crossing itself needs nothing past it; the
approach does, so chop right at the level is one alert (PL < 11.69 crossed
9 times on 2026-12-11 without it). A condition already true when the alert
is set, or within that 0.05 of it, waits for price to come from 0.05 away. Alerts re-arm -- every crossing fires -- and
last for the session only -- or, set ahead of time, in tickers.txt: 'alert'
lines, and 'long'/'short' for the biases (astor.core.session_file).

The moving average is the one a chart draws on a daily bar still forming:
the last N-1 daily closes and the price now. 'Green' and 'red' are against
the prior session's close.

A bias -- the way the trader means to trade the name -- alerts when price
starts going that way, on three signals, each in ADR(14) dollars. For a
long (a short mirrors it):

    avwap     a close more than 0.05 ADR above AVWAP -- AVT's crossing
              threshold, without its volume. Re-arms on a close more than
              0.05 ADR below AVWAP: a band either side of the line, so
              chop inside it is one alert (CRTO crossed 10 times on
              2026-12-09 when any close below re-armed it).
    pdc       a close more than 0.05 ADR above the prior close -- red to
              green; re-arms on a close more than 0.05 ADR below it. (r2g
              and g2r until 2026-12-21.)
    pdh, pdl  the same across the prior day's high and its low: a long's
              breakout over PDH and its reclaim of PDL, a short's
              breakdown under PDL and its loss of PDH (2026-12-21).
    reversal  a drop of 0.5 ADR -- or 2.5% if still 0.4 ADR -- highest
              high to lowest low after it, then a close 0.2 ADR off that
              low on a later bar. The next needs a
              fresh drop from a high made after it.

Nothing fires on a bar before 9:34, AVT's earliest touch: the opening
minutes whipsaw. A crossing then isn't lost -- it fires on the first bar
from 9:34 if it still holds.

Nothing fires on a thin name either: under 50,000 shares or $2m traded
so far today ($5m until 2026-12-15), the trader's Deepvue liquidity
floors. A crossing then is
used up, not held -- the alert re-arms as usual -- so a name that comes
alive doesn't fire a backlog all at once.

Regular-hours bars only, which are all live is sent. A price or MA alert
set beside a bias ('AAPL s, < 345') is its own alert, whatever the bias:
the bias doesn't gate it. Alerts only -- no entry, stop or size yet.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import time

from astor.core.indicators import SessionIndicators
from astor.core.order_entry import CommandError, round_to_tick
from astor.core.types import BarEvent, DailyLevels

# The longest moving average: replay's MA_CLOSES keeps the daily closes for it.
MA_MAX = 200

ALERT_USAGE = (
    "alert SYM > PRICE|avwap|maN|pdh|pdl|pdc, alert SYM < ... (ma2 to ma200), alert SYM g2r|r2g (< pdc, > pdc),"
    " alert SYM l|s (a long or short bias), several with ', '"
    "  e.g. 'alert NVDA > 150', 'alert QCOM < avwap', 'alert AAPL s, < 345'"
)
# The bias signals, in ADR(14) dollars
BIAS_AVWAP_ADR = 0.05   # past AVWAP: AVT's recovery_adr
BIAS_DAY_ADR = 0.05     # past the prior close, as BIAS_AVWAP_ADR
BIAS_PD_ADR = 0.05      # past the prior day's high or low, the same
REVERSAL_LEG_ADR = 0.5  # the move against the bias (0.4 until 2026-12-14)
REVERSAL_LEG_PCT = 2.5  # or this percent of where it started,
REVERSAL_LEG_PCT_ADR = 0.4  # if still this many ADR
REVERSAL_BACK_ADR = 0.2  # and back
_BIAS_WORDS = {"l": ">", "long": ">", "s": "<", "short": "<"}
# How far the other side of its level a plain alert has to have been to arm
PRICE_BAND_ADR = 0.05
# No alert on a bar starting before this; see the module docstring
ALERTS_FROM = time(9, 34)
# The day's volume so far a name needs before its alerts show
MIN_SHARES = 50_000
MIN_DOLLARS = 2_000_000  # 5_000_000 until 2026-12-15


def _leg_ok(leg: float, adr: float, start: float) -> bool:
    """The reversal's leg is big enough: 0.5 ADR, or 2.5% of where it
    started if still 0.4 ADR -- the REV setup's percent route, for a name
    whose ADR runs wide (NET's 2.6% and 3.0% pullbacks on 2026-12-15 were
    0.41x and 0.46x). The floor keeps a 15%-ADR name's 2.5% wiggles out:
    without it, 47 reversals that day were 88; with it, 66."""
    return leg >= REVERSAL_LEG_ADR * adr or (
        REVERSAL_LEG_PCT > 0
        and start > 0
        and leg >= REVERSAL_LEG_PCT_ADR * adr
        and leg / start * 100 >= REVERSAL_LEG_PCT
    )


def thin(indicators: SessionIndicators | None) -> bool:
    """Under MIN_SHARES or MIN_DOLLARS traded today so far; not when
    there's nothing to tell by."""
    return indicators is not None and (
        indicators.cum_volume < MIN_SHARES or indicators.cum_vol_price < MIN_DOLLARS
    )


@dataclass(frozen=True)
class AlertSpec:
    symbol: str
    # 'price' | 'avwap' | 'ma' | 'pdh' | 'pdl' | 'g2r' | 'r2g' | 'bias'
    kind: str
    # '>' or '<'; g2r is '<' the prior close, r2g '>' it; a long bias '>'
    op: str
    price: float | None = None
    ma: int | None = None

    def label(self) -> str:
        if self.kind in ("g2r", "r2g"):
            return f"{self.op} pdc"  # said as typed most often, 2026-12-21
        if self.kind == "bias":
            return "long bias" if self.op == ">" else "short bias"
        what = (
            f"{self.price:.2f}" if self.kind == "price"
            else f"ma{self.ma}" if self.kind == "ma" else self.kind
        )
        return f"{self.op} {what}"


def parse_alert(rest: str) -> AlertSpec:
    tokens = rest.replace(">", " > ").replace("<", " < ").split()
    if len(tokens) < 2:
        raise CommandError(ALERT_USAGE)
    symbol = tokens[0].upper().replace(".", " ")
    if len(tokens) == 2:
        word = tokens[1].lower()
        if word in _BIAS_WORDS:
            return AlertSpec(symbol, "bias", _BIAS_WORDS[word])
        if word not in ("g2r", "r2g"):
            raise CommandError(f"'{tokens[1]}' isn't g2r, r2g, l or s; {ALERT_USAGE}")
        return AlertSpec(symbol, word, "<" if word == "g2r" else ">")
    if len(tokens) != 3 or tokens[1] not in (">", "<"):
        raise CommandError(ALERT_USAGE)
    op, what = tokens[1], tokens[2].lower()
    if what in ("avwap", "pdh", "pdl"):
        return AlertSpec(symbol, what, op)
    if what == "pdc":  # the same alert as r2g / g2r, easier said
        return AlertSpec(symbol, "r2g" if op == ">" else "g2r", op)
    if what.startswith("ma") or what.endswith("ma"):
        try:
            n = int(what[2:] if what.startswith("ma") else what[:-2])
        except ValueError:
            raise CommandError(f"'{tokens[2]}' isn't a moving average (ma10, ma20, ma50, ma200)") from None
        if not 2 <= n <= MA_MAX:
            raise CommandError(f"moving averages go from ma2 to ma{MA_MAX}")
        return AlertSpec(symbol, "ma", op, ma=n)
    try:
        price = float(what)
    except ValueError:
        raise CommandError(f"'{tokens[2]}' isn't a price, avwap, maN, pdh, pdl or pdc; {ALERT_USAGE}") from None
    if price <= 0:
        raise CommandError("the price must be above 0")
    return AlertSpec(symbol, "price", op, price=round_to_tick(price))


def parse_alerts(rest: str) -> list[AlertSpec]:
    """'AAPL s, < 345, < ma50': the symbol once, then ', ' between alerts."""
    first, *more = rest.split(",")
    head = parse_alert(first)
    return [head] + [parse_alert(f"{head.symbol} {part}") for part in more if part.strip()]


def reference(
    spec: AlertSpec, price: float, levels: DailyLevels | None,
    indicators: SessionIndicators | None,
) -> float | None:
    """The level `price` is judged against right now, or None when it
    can't be had yet (no AVWAP before the first bar, too few daily closes)."""
    if spec.kind == "price":
        return spec.price
    if spec.kind == "avwap":
        return indicators.avwap if indicators is not None else None
    if levels is None:
        return None
    if spec.kind == "ma":
        assert spec.ma is not None
        prior = levels.closes[-(spec.ma - 1):]
        if len(prior) < spec.ma - 1:
            return None
        return (sum(prior) + price) / spec.ma
    if spec.kind in ("pdh", "pdl"):
        return (levels.pdh if spec.kind == "pdh" else levels.pdl) or None
    return levels.prev_close or None


def side(spec: AlertSpec, price: float, ref: float | None, band: float = 0.0) -> bool | None:
    """True on the condition's side, False more than `band` on the other,
    None when that can't be told or changes nothing -- no level, exactly on
    it, or the other side but within `band` of it."""
    if ref is None or price == ref:
        return None
    past = price - ref if spec.op == ">" else ref - price
    return True if past > 0 else False if past < -band else None


def band(levels: DailyLevels | None) -> float:
    """PRICE_BAND_ADR in dollars; none without an ADR."""
    return PRICE_BAND_ADR * levels.adr if levels is not None and levels.adr else 0.0


@dataclass
class PriceAlert:
    spec: AlertSpec
    # The side the last close was on; a fire needs a False before a True
    last: bool | None = None
    fired: int = 0


@dataclass
class PriceAlertBook:
    alerts: list[PriceAlert] = field(default_factory=list)
    # One bias a symbol: setting the other way replaces it
    biases: dict[str, BiasWatch] = field(default_factory=dict)

    def set_bias(self, spec: AlertSpec) -> tuple[BiasWatch | None, AlertSpec | None]:
        """(the new watch, the bias it replaced); no watch when the same
        bias is already set."""
        old = self.biases.get(spec.symbol)
        if old is not None and old.spec == spec:
            return None, None
        self.biases[spec.symbol] = BiasWatch(spec)
        return self.biases[spec.symbol], old.spec if old is not None else None

    def add(self, spec: AlertSpec, start: bool | None) -> PriceAlert | None:
        """Set an alert, starting from the side `start` says the price is
        on now. None when the same one is already set."""
        if any(a.spec == spec for a in self.alerts):
            return None
        alert = PriceAlert(spec, start)
        self.alerts.append(alert)
        return alert

    def remove(self, symbol: str, spec: AlertSpec | None = None) -> list[AlertSpec]:
        """`symbol`'s alerts and bias, or just `spec`; what was removed."""
        gone = [a for a in self.alerts if a.spec.symbol == symbol and spec in (None, a.spec)]
        self.alerts = [a for a in self.alerts if a not in gone]
        removed = [a.spec for a in gone]
        bias = self.biases.get(symbol)
        if bias is not None and spec in (None, bias.spec):
            removed.append(self.biases.pop(symbol).spec)
        return removed

    def on_bar(
        self, bar: BarEvent, levels: DailyLevels | None, indicators: SessionIndicators | None,
    ) -> list[tuple[BiasWatch, str, str]]:
        """One completed bar against the symbol's bias: (watch, signal, what)."""
        watch = self.biases.get(bar.symbol)
        if watch is None:
            return []
        quiet = bar.start.time() < ALERTS_FROM
        fired = watch.on_bar(bar, levels, indicators, quiet, thin(indicators))
        return [(watch, name, what) for name, what in fired]

    def on_close(
        self, symbol: str, close: float, levels: DailyLevels | None,
        indicators: SessionIndicators | None, quiet: bool = False,
    ) -> list[tuple[PriceAlert, float]]:
        """One completed bar's close: the alerts it crossed, each with the
        level it crossed. `quiet`, before ALERTS_FROM: a crossing waits --
        the alert stays on the far side -- to fire on a later close that
        still holds. On a thin name a crossing is used up unfired."""
        silent = thin(indicators)
        fired = []
        for a in self.alerts:
            if a.spec.symbol != symbol:
                continue
            ref = reference(a.spec, close, levels, indicators)
            now = side(a.spec, close, ref, band(levels))
            if now is None:
                continue
            if now and a.last is False and not silent:
                if quiet:
                    continue
                a.fired += 1
                fired.append((a, ref))
            a.last = now
        return fired


def _pd_levels(levels: DailyLevels) -> list[tuple[str, float]]:
    return [(n, v) for n, v in (("pdh", levels.pdh), ("pdl", levels.pdl)) if v]


@dataclass
class BiasWatch:
    """A bias on one symbol and the state of its signals."""

    spec: AlertSpec
    # Armed: the price was last past the band on the far side -- 0.05 ADR
    # below AVWAP, or below the prior close, for a long -- so the next
    # crossing counts.
    avwap_armed: bool = False
    day_armed: bool = False
    # The same for the prior day's high and low, by name
    pd_armed: dict[str, bool] = field(default_factory=lambda: {"pdh": False, "pdl": False})
    # The reversal's leg: the extreme the move against the bias started
    # from (the high, for a long) and the furthest it has got since.
    start: float | None = None
    far: float | None = None
    fired: dict[str, int] = field(default_factory=dict)

    @property
    def long(self) -> bool:
        return self.spec.op == ">"

    @property
    def direction(self) -> str:
        return "long" if self.long else "short"

    def _past(self, a: float, b: float) -> float:
        """How far `a` is past `b` the bias's way."""
        return a - b if self.long else b - a

    def _pd_words(self, name: str, level: float) -> str:
        # The level the bias's way is a break; the other, a reclaim or a loss
        words = {
            (True, "pdh"): "broke out over PDH", (True, "pdl"): "reclaimed PDL",
            (False, "pdl"): "broke down under PDL", (False, "pdh"): "lost PDH",
        }[(self.long, name)]
        return f"{words} {level:.2f}"

    def seed(self, close: float | None, levels: DailyLevels | None,
             ind: SessionIndicators | None) -> None:
        """Where things stand when the bias is set: which crossings are
        already armed, and the day's leg so far -- a drop from the high
        before the low counts for a long set after it."""
        avwap = ind.avwap if ind is not None else None
        adr = levels.adr if levels is not None else 0.0
        if close is not None and avwap is not None:
            self.avwap_armed = self._past(close, avwap) < -BIAS_AVWAP_ADR * adr
        if close is not None and levels is not None and levels.prev_close:
            self.day_armed = self._past(close, levels.prev_close) < -BIAS_DAY_ADR * adr
        if close is not None and levels is not None:
            for name, level in _pd_levels(levels):
                self.pd_armed[name] = self._past(close, level) < -BIAS_PD_ADR * adr
        if ind is None or ind.session_high is None or ind.session_low is None:
            return
        hi, lo = (ind.session_high, ind.session_low)
        hi_at, lo_at = ind.session_high_at, ind.session_low_at
        start, far = (hi, lo) if self.long else (lo, hi)
        start_at, far_at = (hi_at, lo_at) if self.long else (lo_at, hi_at)
        self.start = start
        if start_at is not None and far_at is not None and far_at > start_at:
            self.far = far

    def on_bar(self, bar: BarEvent, levels: DailyLevels | None,
               ind: SessionIndicators | None, quiet: bool = False,
               silent: bool = False) -> list[tuple[str, str]]:
        """One completed bar: the signals it fired, each (name, what).
        `quiet`: nothing fires, and nothing is used up -- the crossing
        stays armed, the leg stays -- so a signal still holding on the
        first bar that isn't quiet fires then. `silent`, a thin name: the
        signals are used up as usual, and none shown."""
        if levels is None or not levels.adr:
            return []
        adr, close, out = levels.adr, bar.close, []

        avwap = ind.avwap if ind is not None else None
        if avwap is not None:
            if self._past(close, avwap) < -BIAS_AVWAP_ADR * adr:
                self.avwap_armed = True
            elif self.avwap_armed and self._past(close, avwap) > BIAS_AVWAP_ADR * adr and not quiet:
                self.avwap_armed = False
                out.append(("avwap", f"crossed AVWAP {avwap:.2f}"))

        pc = levels.prev_close
        if pc:
            if self._past(close, pc) < -BIAS_DAY_ADR * adr:
                self.day_armed = True
            elif self.day_armed and self._past(close, pc) > BIAS_DAY_ADR * adr and not quiet:
                self.day_armed = False
                out.append(("pdc", f"{'red to green over' if self.long else 'green to red under'} PDC {pc:.2f}"))

        for name, level in _pd_levels(levels):
            if self._past(close, level) < -BIAS_PD_ADR * adr:
                self.pd_armed[name] = True
            elif self.pd_armed[name] and self._past(close, level) > BIAS_PD_ADR * adr and not quiet:
                self.pd_armed[name] = False
                out.append((name, self._pd_words(name, level)))

        # The reversal: a long's leg starts at a high, runs to a low.
        start_px, far_px = (bar.high, bar.low) if self.long else (bar.low, bar.high)
        if self.start is None or self._past(self.start, start_px) < 0:
            self.start, self.far = start_px, None   # a new high: the leg starts over
        # The low has to be an earlier bar's: one bar's wick down and close
        # back is the bar, not a reversal (PL's opening minutes, 2026-12-11).
        on_this_bar = self.far is None or self._past(self.far, far_px) > 0
        if on_this_bar:
            self.far = far_px
        leg = self._past(self.start, self.far)
        back = self._past(close, self.far)
        if not quiet and not on_this_bar and _leg_ok(leg, adr, self.start) and back >= REVERSAL_BACK_ADR * adr:
            out.append(("reversal", f"reversal: {leg / adr:.2f}x ADR {'down' if self.long else 'up'} "
                                    f"from {self.start:.2f} to {self.far:.2f}, back {back / adr:.2f}x"))
            self.start, self.far = start_px, None   # the next needs a fresh leg
        if silent:
            return []
        for name, _ in out:
            self.fired[name] = self.fired.get(name, 0) + 1
        return out
