"""Price alerts the trader sets in the live console -- `alert NVDA > 150` --
with no IBKR in it, so every rule here is testable on hand-built input.

    alert SYM > PRICE | < PRICE     a 1-min close past a price
    alert SYM > avwap | < avwap     ... past today's AVWAP
    alert SYM > ma50 | < ma20       ... past an N-day moving average, ma2 to ma200 (50ma too)
    alert SYM g2r | r2g             green to red / red to green on the day

Each fires on the close that crosses: a close on the condition's side after
one on the other side. A condition already true when the alert is set waits
for a close back across first. Alerts re-arm -- every crossing fires -- and
last for the session only -- or, set ahead of time, in a file `live` reads
at the start (`--alerts-file`): one per line, as typed after `alert`.

The moving average is the one a chart draws on a daily bar still forming:
the last N-1 daily closes and the price now. 'Green' and 'red' are against
the prior session's close.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from astor.core.indicators import SessionIndicators
from astor.core.order_entry import CommandError, round_to_tick
from astor.core.types import DailyLevels

# The longest moving average: replay's MA_CLOSES keeps the daily closes for it.
MA_MAX = 200

ALERT_USAGE = (
    "alert SYM > PRICE|avwap|maN, alert SYM < PRICE|avwap|maN (ma2 to ma200), alert SYM g2r|r2g"
    "  e.g. 'alert NVDA > 150', 'alert QCOM < avwap', 'alert NVDA r2g'"
)


@dataclass(frozen=True)
class AlertSpec:
    symbol: str
    # 'price' | 'avwap' | 'ma' | 'g2r' | 'r2g'
    kind: str
    # '>' or '<'; g2r is '<' the prior close, r2g '>' it
    op: str
    price: float | None = None
    ma: int | None = None

    def label(self) -> str:
        if self.kind in ("g2r", "r2g"):
            return self.kind
        what = (
            f"{self.price:.2f}" if self.kind == "price"
            else "avwap" if self.kind == "avwap" else f"ma{self.ma}"
        )
        return f"{self.op} {what}"


def parse_alert(rest: str) -> AlertSpec:
    tokens = rest.replace(">", " > ").replace("<", " < ").split()
    if len(tokens) < 2:
        raise CommandError(ALERT_USAGE)
    symbol = tokens[0].upper().replace(".", " ")
    if len(tokens) == 2:
        word = tokens[1].lower()
        if word not in ("g2r", "r2g"):
            raise CommandError(f"'{tokens[1]}' isn't g2r or r2g; {ALERT_USAGE}")
        return AlertSpec(symbol, word, "<" if word == "g2r" else ">")
    if len(tokens) != 3 or tokens[1] not in (">", "<"):
        raise CommandError(ALERT_USAGE)
    op, what = tokens[1], tokens[2].lower()
    if what == "avwap":
        return AlertSpec(symbol, "avwap", op)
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
        raise CommandError(f"'{tokens[2]}' isn't a price, avwap or maN; {ALERT_USAGE}") from None
    if price <= 0:
        raise CommandError("the price must be above 0")
    return AlertSpec(symbol, "price", op, price=round_to_tick(price))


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
    return levels.prev_close or None


def side(spec: AlertSpec, price: float, ref: float | None) -> bool | None:
    """True on the condition's side, False on the other, None when it
    can't be told -- no level, or exactly on it (which changes nothing)."""
    if ref is None or price == ref:
        return None
    return price > ref if spec.op == ">" else price < ref


@dataclass
class PriceAlert:
    spec: AlertSpec
    # The side the last close was on; a fire needs a False before a True
    last: bool | None = None
    fired: int = 0


@dataclass
class PriceAlertBook:
    alerts: list[PriceAlert] = field(default_factory=list)

    def add(self, spec: AlertSpec, start: bool | None) -> PriceAlert | None:
        """Set an alert, starting from the side `start` says the price is
        on now. None when the same one is already set."""
        if any(a.spec == spec for a in self.alerts):
            return None
        alert = PriceAlert(spec, start)
        self.alerts.append(alert)
        return alert

    def remove(self, symbol: str, spec: AlertSpec | None = None) -> list[PriceAlert]:
        gone = [a for a in self.alerts if a.spec.symbol == symbol and spec in (None, a.spec)]
        self.alerts = [a for a in self.alerts if a not in gone]
        return gone

    def on_close(
        self, symbol: str, close: float, levels: DailyLevels | None,
        indicators: SessionIndicators | None,
    ) -> list[tuple[PriceAlert, float]]:
        """One completed bar's close: the alerts it crossed, each with the
        level it crossed."""
        fired = []
        for a in self.alerts:
            if a.spec.symbol != symbol:
                continue
            ref = reference(a.spec, close, levels, indicators)
            now = side(a.spec, close, ref)
            if now is None:
                continue
            if now and a.last is False:
                a.fired += 1
                fired.append((a, ref))
            a.last = now
        return fired


def parse_alert_file(text: str) -> tuple[list[AlertSpec], list[str]]:
    """An alerts file: 'NVDA > 150' a line, as typed after `alert`; '#'
    starts a comment. The alerts it sets, and a line for each it couldn't
    read -- those are skipped, not fatal: the file was written the night
    before, and the session should start anyway."""
    specs, errors = [], []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            specs.append(parse_alert(line))
        except CommandError as e:
            errors.append(f"line {n} '{line}': {e}")
    return specs, errors
