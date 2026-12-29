"""Price alerts: parsing, and which closes fire them, on hand-built input.

uv run python -m astor.test_price_alerts
"""

from __future__ import annotations

from datetime import date, time

from astor.core.order_entry import CommandError
from astor.core.price_alerts import (
    AlertSpec,
    PriceAlertBook,
    parse_alert,
    reference,
    side,
)
from astor.core.types import DailyLevels

# A day's volume so far past the thin-name floors
_TRADED = {"cum_volume": 100_000.0, "cum_vol_price": 10_000_000.0}

def check(label: str, got, want) -> None:
    assert got == want, f"{label}: expected {want}, got {got}"


def raises(label: str, fn, *args) -> None:
    try:
        fn(*args)
    except CommandError:
        return
    raise AssertionError(f"{label}: expected CommandError")


def _levels(prev_close: float = 100.0, closes: tuple[float, ...] = ()) -> DailyLevels:
    return DailyLevels("XYZ", date(2026, 12, 4), 101.0, 99.0, 3.0, prev_close, 14, 1e6, closes)


class _Ind:
    def __init__(self, avwap, cum_volume=100_000.0, cum_vol_price=10_000_000.0):
        self.avwap, self.cum_volume, self.cum_vol_price = avwap, cum_volume, cum_vol_price


def test_parse() -> None:
    check("price", parse_alert("nvda > 150"), AlertSpec("NVDA", "price", ">", price=150.0))
    check("no spaces", parse_alert("QCOM <200"), AlertSpec("QCOM", "price", "<", price=200.0))
    check("avwap", parse_alert("NVDA > AVWAP"), AlertSpec("NVDA", "avwap", ">"))
    check("ma50", parse_alert("NVDA > ma50"), AlertSpec("NVDA", "ma", ">", ma=50))
    check("50ma too", parse_alert("NVDA > 50ma"), AlertSpec("NVDA", "ma", ">", ma=50))
    check("g2r", parse_alert("NVDA g2r"), AlertSpec("NVDA", "g2r", "<"))
    check("r2g", parse_alert("NVDA R2G"), AlertSpec("NVDA", "r2g", ">"))
    check("label", parse_alert("NVDA < 150.5").label(), "< 150.50")
    raises("no condition", parse_alert, "NVDA")
    raises("no op", parse_alert, "NVDA 150")
    raises("ma201 is past what's fetched", parse_alert, "NVDA > ma201")
    raises("not a level", parse_alert, "NVDA > vwap")
    raises("unknown word", parse_alert, "NVDA g2g")


def test_a_price_fires_on_the_close_that_crosses_and_re_arms() -> None:
    book = PriceAlertBook()
    book.add(parse_alert("XYZ > 150"), start=False)
    closes = [149.0, 150.0, 150.5, 151.0, 149.9, 150.2]
    fired = [bool(book.on_close("XYZ", c, None, None)) for c in closes]
    # 150.00 exactly changes nothing; 150.50 crosses; back under, then over
    check("crossings only", fired, [False, False, True, False, False, True])
    check("counted", book.alerts[0].fired, 2)
    check("other symbols ignored", book.on_close("ABC", 200.0, None, None), [])


def test_already_true_waits_for_a_close_back_across() -> None:
    book = PriceAlertBook()
    book.add(parse_alert("XYZ < 200"), start=True)
    check("still under: nothing", book.on_close("XYZ", 190.0, None, None), [])
    check("over", book.on_close("XYZ", 201.0, None, None), [])
    check("back under: fires", len(book.on_close("XYZ", 199.0, None, None)), 1)


def test_unknown_start_needs_one_close_to_learn_the_side() -> None:
    book = PriceAlertBook()
    book.add(parse_alert("XYZ > avwap"), start=None)
    check("first close: learns", book.on_close("XYZ", 101.0, None, _Ind(100.0)), [])
    check("under", book.on_close("XYZ", 99.0, None, _Ind(100.0)), [])
    hit = book.on_close("XYZ", 100.5, None, _Ind(100.2))
    check("over avwap", [(a.spec.label(), ref) for a, ref in hit], [("> avwap", 100.2)])
    check("no avwap yet: skipped", book.on_close("XYZ", 50.0, None, _Ind(None)), [])


def test_green_and_red_against_the_prior_close() -> None:
    lv = _levels(prev_close=100.0)
    book = PriceAlertBook()
    book.add(parse_alert("XYZ g2r"), start=None)
    book.add(parse_alert("XYZ r2g"), start=None)
    seq = [101.0, 100.0, 99.5, 100.2, 99.9]
    got = [[a.spec.kind for a, _ in book.on_close("XYZ", c, lv, None)] for c in seq]
    # flat at 100.00 is neither; the gap-up open learns green without firing
    check("flips", got, [[], [], ["g2r"], ["r2g"], ["g2r"]])


def test_moving_average_includes_the_price_now() -> None:
    lv = _levels(closes=tuple(float(c) for c in range(1, 51)))  # 1..50
    spec = parse_alert("XYZ > ma50")
    # the last 49 closes (2..50) and the price now
    check("ma50", reference(spec, 60.0, lv, None), (sum(range(2, 51)) + 60.0) / 50)
    check("ma3", reference(parse_alert("XYZ > ma3"), 60.0, lv, None), (49 + 50 + 60) / 3)
    check("too few closes", reference(spec, 60.0, _levels(closes=(1.0, 2.0)), None), None)
    year = _levels(closes=tuple(float(c) for c in range(1, 201)))  # 1..200
    check("ma200", reference(parse_alert("XYZ < ma200"), 60.0, year, None), (sum(range(2, 201)) + 60.0) / 200)
    check("ma10 and ma20", (parse_alert("XYZ > ma10").ma, parse_alert("XYZ < 20ma").ma), (10, 20))
    check("ma200 with 50 closes: not yet", reference(parse_alert("XYZ < ma200"), 60.0, lv, None), None)
    raises("past ma200", parse_alert, "XYZ > ma201")
    check("side", side(spec, 30.0, reference(spec, 30.0, lv, None)), True)


def test_duplicates_and_removal() -> None:
    book = PriceAlertBook()
    check("set", book.add(parse_alert("XYZ > 150"), False) is not None, True)
    check("again: refused", book.add(parse_alert("XYZ > 150"), False), None)
    book.add(parse_alert("XYZ g2r"), None)
    book.add(parse_alert("ABC r2g"), None)
    check("one", len(book.remove("XYZ", parse_alert("XYZ g2r"))), 1)
    check("all of XYZ", len(book.remove("XYZ")), 1)
    check("ABC left", [a.spec.symbol for a in book.alerts], ["ABC"])


def test_live_sets_from_the_last_close() -> None:
    import re
    from types import SimpleNamespace as NS

    from astor.drivers.live import LiveDriver

    d = LiveDriver.__new__(LiveDriver)
    d.price_alerts, d._subs, d._pending = PriceAlertBook(), {"XYZ": None}, {"PRE"}
    scanner = NS(levels={"XYZ": _levels(), "PRE": _levels(prev_close=148.0)},
                 indicators={"XYZ": NS(last_close=151.0, avwap=150.0, **_TRADED)})

    def plain(t):
        return re.sub(r"\x1b\[[0-9;]*m", "", t)

    out = plain(d.add_price_alert(scanner, parse_alert("XYZ > 150")))
    check("already over", out, "alert set: XYZ > 150.00 -- now 151.00 vs 150.00, already there: fires after it's been 0.05 ADR back and crosses again")
    check("starts on the true side", d.price_alerts.alerts[0].last, True)
    out = plain(d.add_price_alert(scanner, parse_alert("PRE > 150")))
    check("pre-market: from the prior close", (out.endswith("now 148.00 vs 150.00"), d.price_alerts.alerts[1].last), (True, False))
    check("not watched", d.add_price_alert(scanner, parse_alert("ABC > 1")), "ABC isn't on the watchlist -- 'add ABC' first.")
    check("ma without closes", d.add_price_alert(scanner, parse_alert("XYZ > ma50")), "XYZ has 0 daily closes -- not enough for ma50.")


def test_mute_silences_price_alerts() -> None:
    from datetime import datetime
    from types import SimpleNamespace as NS
    from zoneinfo import ZoneInfo

    import astor.drivers.live as live
    from astor.drivers.live import LiveDriver

    d = LiveDriver.__new__(LiveDriver)
    d.price_alerts, d._subs, d._pending = PriceAlertBook(), {"XYZ": None}, set()
    d.price_alerts.add(parse_alert("XYZ > 150"), False)
    scanner = NS(levels={"XYZ": _levels()}, indicators={}, curves={})
    store = NS(record_alert=lambda *a, **k: None, commit=lambda: None)
    ET = ZoneInfo("America/New_York")
    bells = []
    shown = live._print_alert
    live._print_alert = lambda text, bell=True: bells.append(bell)
    try:
        for muted, close in ((True, 151.0), (True, 149.0), (False, 152.0)):
            d.muted = muted
            bar = NS(symbol="XYZ", volume=100, close=close, start=datetime(2026, 12, 8, 10, 0, tzinfo=ET),
                     end=datetime(2026, 12, 8, 10, 1, tzinfo=ET))
            d._on_price_alerts(scanner, bar, "run", store)
    finally:
        live._print_alert = shown
    check("shown both times, the bell only unmuted", bells, [False, True])



def test_plain_alert_recorded_long_or_short() -> None:
    """One kind with a bias's: '<' a short, '>' a long, the condition as
    the signal; no curve, no RVOL."""
    import re
    from types import SimpleNamespace as NS

    import astor.drivers.live as live
    from astor.drivers.live import LiveDriver

    d = LiveDriver.__new__(LiveDriver)
    d.price_alerts, d._subs, d._pending, d.muted = PriceAlertBook(), {"XYZ": None}, set(), False
    d.price_alerts.add(parse_alert("XYZ < 99"), False)
    d.price_alerts.add(parse_alert("XYZ < avwap"), False)
    scanner = NS(levels={"XYZ": _levels()}, curves={}, indicators={"XYZ": NS(avwap=99.5, **_TRADED)})
    recorded, shown = [], []
    store = NS(record_alert=lambda *a, **k: recorded.append((a[1], a[3], a[7]["signal"], a[7]["level"], a[7]["rvol"])),
               commit=lambda: None)
    keep = live._print_alert
    live._print_alert = lambda text, bell=True: shown.append(re.sub(r"\x1b\[[0-9;]*m", "", text))
    try:
        d._on_price_alerts(scanner, _bars((99.0, 98.8, 98.9))[0], "run", store)
    finally:
        live._print_alert = keep
    check("recorded short", recorded,
          [("price_alert", "short", "< 99.00", 99.0, None), ("price_alert", "short", "< avwap", 99.5, None)])
    check("shown", [x.split("] ")[1] for x in shown], [
        "PRICE ALERT XYZ short rvol n/a: < 99.00, close 98.90",
        "PRICE ALERT XYZ short rvol n/a: < avwap (99.50), close 98.90",
    ])

def _bars(*hlc):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from astor.core.types import BarEvent

    t0 = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("America/New_York"))
    return [BarEvent("XYZ", t0 + timedelta(minutes=i), t0 + timedelta(minutes=i + 1), c, h, lo, c, 1000.0)
            for i, (h, lo, c) in enumerate(hlc)]


def _run(watch, bars, ind=None):
    from types import SimpleNamespace as NS

    ind = ind or NS(avwap=None)
    return [[name for name, _ in watch.on_bar(b, _levels(), ind)] for b in bars]


def test_bias_parsing() -> None:
    from astor.core.price_alerts import parse_alerts
    from astor.core.session_file import parse_tickers_file

    check("short", parse_alert("AAPL s"), AlertSpec("AAPL", "bias", "<"))
    check("long, spelled out", parse_alert("aapl long"), AlertSpec("AAPL", "bias", ">"))
    check("with conditions: each its own", parse_alerts("AAPL s, < 345, < ma50"), [
        AlertSpec("AAPL", "bias", "<"), AlertSpec("AAPL", "price", "<", price=345.0),
        AlertSpec("AAPL", "ma", "<", ma=50),
    ])
    check("label", parse_alert("AAPL s").label(), "short bias")
    check("in the file too", parse_tickers_file("alert AAPL l, > ma20  # swing\n")[0].alerts,
          [AlertSpec("AAPL", "bias", ">"), AlertSpec("AAPL", "ma", ">", ma=20)])
    raises("not a bias", parse_alert, "AAPL x")


def test_bias_avwap_cross() -> None:
    """ADR 3.00, so the cross is 0.15 past AVWAP, and so is the re-arm the
    other way: chop inside the band is one alert."""
    from types import SimpleNamespace as NS

    from astor.core.price_alerts import BiasWatch

    w = BiasWatch(parse_alert("XYZ l"))
    closes = [99.8, 100.1, 100.2, 100.05, 100.3, 99.9, 100.2, 99.8, 100.16]
    got = _run(w, _bars(*[(c, c, c) for c in closes]), NS(avwap=100.0))
    check("crossed; 0.10 below isn't a re-arm; 0.20 below is", [("avwap" in g) for g in got],
          [False, False, True, False, False, False, False, False, True])
    w = BiasWatch(parse_alert("XYZ s"))
    got = _run(w, _bars(*[(c, c, c) for c in (100.2, 99.9, 99.8)]), NS(avwap=100.0))
    check("short: down through", [("avwap" in g) for g in got], [False, False, True])


def test_bias_red_to_green_past_a_twentieth_of_adr() -> None:
    from astor.core.price_alerts import BiasWatch

    w = BiasWatch(parse_alert("XYZ l"))
    closes = [99.5, 100.1, 100.2, 100.05, 100.3, 99.9, 100.2, 99.8, 100.16]
    got = _run(w, _bars(*[(c, c, c) for c in closes]))
    check("0.15 past the prior close; again only after 0.15 red", [("pdc" in g) for g in got],
          [False, False, True, False, False, False, False, False, True])
    w = BiasWatch(parse_alert("XYZ s"))
    got = _run(w, _bars(*[(c, c, c) for c in (100.5, 99.9, 99.8)]))
    check("short: down through it", got, [[], [], ["pdc"]])
    w = BiasWatch(parse_alert("XYZ s"))
    w.on_bar(_bars((100.5, 100.5, 100.5))[0], _levels(), None)
    out = w.on_bar(_bars((99.8, 99.8, 99.8))[0], _levels(), None)
    check("short's words", out, [("pdc", "green to red under PDC 100.00")])


def test_pdh_pdl_alerts() -> None:
    """PDH 101, PDL 99, ADR 3.00: a close crossing either, with the usual
    0.15 band to arm."""
    from astor.core.price_alerts import PriceAlertBook, reference

    check("parsed", [parse_alert("xyz > PDH"), parse_alert("XYZ < pdl"), parse_alert("XYZ > pdl")],
          [AlertSpec("XYZ", "pdh", ">"), AlertSpec("XYZ", "pdl", "<"), AlertSpec("XYZ", "pdl", ">")])
    check("pdc is r2g and g2r", [parse_alert("XYZ > pdc"), parse_alert("XYZ < PDC")],
          [parse_alert("XYZ r2g"), parse_alert("XYZ g2r")])
    check("and shown as pdc", [parse_alert("XYZ r2g").label(), parse_alert("XYZ g2r").label()],
          ["> pdc", "< pdc"])
    check("labels", [parse_alert("XYZ > pdh").label(), parse_alert("XYZ < pdl").label()], ["> pdh", "< pdl"])
    check("levels", [reference(parse_alert(f"XYZ > {k}"), 100.0, _levels(), None) for k in ("pdh", "pdl")],
          [101.0, 99.0])
    book = PriceAlertBook()
    book.add(parse_alert("XYZ > pdh"), False)
    book.add(parse_alert("XYZ < pdl"), False)
    fired = [[(a.spec.label(), ref) for a, ref in book.on_close("XYZ", c, _levels(), _Ind(None))]
             for c in (100.5, 101.1, 100.9, 98.9)]
    check("over PDH, then under PDL", fired, [[], [("> pdh", 101.0)], [], [("< pdl", 99.0)]])


def test_bias_pdh_and_pdl() -> None:
    """A long: a breakout over PDH (101) and a reclaim of PDL (99); a
    short mirrors it. Each 0.15 past, re-armed 0.15 the other side."""
    from astor.core.price_alerts import BiasWatch

    w = BiasWatch(parse_alert("XYZ l"))
    closes = [98.7, 99.1, 99.2, 100.5, 101.1, 101.2, 100.8, 101.2]
    got = [[n for n in g if n in ("pdh", "pdl")] for g in _run(w, _bars(*[(c, c, c) for c in closes]))]
    check("long: reclaim, then breakout, again after 0.15 back", got,
          [[], [], ["pdl"], [], [], ["pdh"], [], ["pdh"]])
    out = w.on_bar(_bars((98.7, 98.7, 98.7))[0], _levels(), None) + w.on_bar(_bars((99.2, 99.2, 99.2))[0], _levels(), None)
    check("long's words", [t for n, t in out if n == "pdl"], ["reclaimed PDL 99.00"])
    w = BiasWatch(parse_alert("XYZ s"))
    got = [[n for n in g if n in ("pdh", "pdl")] for g in _run(w, _bars(*[(c, c, c) for c in (101.3, 100.8, 99.5, 98.8)]))]
    check("short: lost PDH, then broke down", got, [[], ["pdh"], [], ["pdl"]])
    w = BiasWatch(parse_alert("XYZ l"))
    w.seed(100.0, _levels(), None)
    check("seeded: under PDH armed, over PDL not", (w.pd_armed["pdh"], w.pd_armed["pdl"]), (True, False))


def test_bias_reversal() -> None:
    """ADR 3.00: a 1.20 drop from the high, then 0.60 back up."""
    from astor.core.price_alerts import BiasWatch

    w = BiasWatch(parse_alert("XYZ l"))
    bars = _bars(
        (110.0, 109.8, 109.9),   # the high
        (109.9, 108.5, 108.6),
        (108.7, 108.6, 108.65),  # low 108.5: a 1.50 drop
        (109.0, 108.8, 109.0),   # 0.50 back: not yet
        (109.2, 109.0, 109.15),  # 0.65 back: fires
        (109.5, 109.3, 109.4),   # no fresh drop since
    )
    got = _run(w, bars)
    check("fires once", [("reversal" in g) for g in got], [False, False, False, False, True, False])
    check("counted", w.fired, {"reversal": 1})
    w = BiasWatch(parse_alert("XYZ l"))
    got = _run(w, _bars((110.0, 109.8, 109.9), (109.9, 109.0, 109.1), (109.8, 109.6, 109.7)))
    check("a 1.00 drop is too small", [("reversal" in g) for g in got], [False, False, False])
    w = BiasWatch(parse_alert("XYZ l"))
    got = _run(w, _bars((110.0, 109.8, 109.9), (109.9, 108.65, 108.7), (109.4, 109.2, 109.3)))
    check("1.35, 0.45 ADR: under 0.5, and 1.2%", [("reversal" in g) for g in got], [False, False, False])
    # The percent route: 2.5% of the high, if still 0.4 ADR (1.20)
    for high, drop, fires, why in (
        (50.0, 1.35, True, "2.7%, 0.45 ADR: fires"),
        (50.0, 1.20, False, "2.4%: short of 2.5%"),
        (30.0, 1.35, True, "4.5%, 0.45 ADR: fires"),
        (30.0, 1.05, False, "3.5%, but 0.35 ADR: under the 0.4 floor"),
    ):
        w = BiasWatch(parse_alert("XYZ l"))
        low = high - drop
        got = _run(w, _bars((high, high - 0.2, high - 0.1), (high - 0.1, low, low + 0.05),
                            (low + 0.7, low + 0.5, low + 0.65)))
        check(why, [("reversal" in g) for g in got], [False, False, fires])
    w = BiasWatch(parse_alert("XYZ l"))
    got = _run(w, _bars((110.0, 108.5, 109.2)))
    check("all in one bar: a wick, not a reversal", got, [[]])
    w = BiasWatch(parse_alert("XYZ s"))
    got = _run(w, _bars((90.2, 90.0, 90.1), (91.6, 90.1, 91.5), (91.5, 90.8, 90.85)))
    check("short: up 1.60 from the low, 0.75 back down", [("reversal" in g) for g in got],
          [False, False, True])


def test_bias_seeds_from_the_day_so_far() -> None:
    """Set after the morning's drop: the leg is already there."""
    from datetime import datetime
    from types import SimpleNamespace as NS
    from zoneinfo import ZoneInfo

    from astor.core.price_alerts import BiasWatch

    et = ZoneInfo("America/New_York")
    ind = NS(avwap=101.0, session_high=104.0, session_low=102.0,
             session_high_at=datetime(2026, 12, 14, 9, 35, tzinfo=et),
             session_low_at=datetime(2026, 12, 14, 9, 50, tzinfo=et))
    w = BiasWatch(parse_alert("XYZ l"))
    w.seed(102.3, _levels(), ind)
    check("leg from the high, avwap not armed: above it", (w.start, w.far, w.avwap_armed, w.day_armed),
          (104.0, 102.0, False, False))
    got = _run(w, _bars((102.7, 102.4, 102.65)), ind)
    check("0.65 back off 102.00: fires", got, [["reversal"]])


def test_bias_set_before_the_open_starts_from_the_prior_close() -> None:
    """EOSE 2026-12-29: the long bias set at 9:11, PDH 1.87 over a 1.81
    prior close. Without a last close nothing armed, and the breakout
    from 9:30 never alerted. From the prior close (100, under PDH 101),
    it fires from 9:34, once the open's quiet is over."""
    from types import SimpleNamespace as NS

    from astor.drivers.live import LiveDriver

    d = LiveDriver.__new__(LiveDriver)
    d.price_alerts, d._subs, d._pending, d.muted = PriceAlertBook(), {"XYZ": None}, set(), False
    d.log_plan = lambda *a, **k: None
    scanner = NS(levels={"XYZ": _levels()}, curves={}, indicators={})
    d.add_price_alert(scanner, parse_alert("XYZ l"))
    w = d.price_alerts.biases["XYZ"]
    check("under PDH: armed", (w.pd_armed["pdh"], w.pd_armed["pdl"]), (True, False))
    check("at the prior close: red to green not armed", w.day_armed, False)
    opening = [(101.5, 101.0, 101.4)]
    out = [n for n, _ in w.on_bar(_bars(*opening)[0], _levels(), None, quiet=True)]
    check("the open's quiet: held", (out, w.pd_armed["pdh"]), ([], True))
    out = [n for n, _ in w.on_bar(_bars((101.6, 101.3, 101.5))[0], _levels(), None)]
    check("fires once it may", out, ["pdh"])


def test_bias_through_the_driver() -> None:
    import re
    from types import SimpleNamespace as NS

    import astor.drivers.live as live
    from astor.drivers.live import LiveDriver

    d = LiveDriver.__new__(LiveDriver)
    d.price_alerts, d._subs, d._pending, d.muted = PriceAlertBook(), {"XYZ": None}, set(), False
    # Half the usual volume by 10:00: RVOL 0.5
    curve = NS(avg_cum_volume_at=lambda t: 2 * _TRADED["cum_volume"])
    scanner = NS(levels={"XYZ": _levels()}, curves={"XYZ": curve}, indicators={"XYZ": NS(
        last_close=99.5, avwap=100.0, session_high=None, session_low=None, **_TRADED)})

    def plain(t):
        return re.sub(r"\x1b\[[0-9;]*m", "", t)

    out = plain(d.add_price_alert(scanner, parse_alert("XYZ s")))
    check("set", out, "bias set: XYZ short bias -- ADR 3.00: avwap, pdc, pdh, pdl, reversal")
    out = plain(d.add_price_alert(scanner, parse_alert("XYZ l")))
    check("flipped", out.startswith("bias set: XYZ long bias (was short bias)"), True)
    recorded, shown = [], []
    store = NS(record_alert=lambda *a, **k: recorded.append((a[1], a[3], a[7]["signal"], a[7]["rvol"])),
               commit=lambda: None)
    keep = live._print_alert
    live._print_alert = lambda text, bell=True: shown.append(plain(text))
    try:
        for bar in _bars((100.2, 100.2, 100.2)):
            d._on_price_alerts(scanner, bar, "run", store)
    finally:
        live._print_alert = keep
    check("recorded: both crossed on the one bar", recorded,
          [("price_alert", "long", "avwap", 0.5), ("price_alert", "long", "pdc", 0.5)])
    check("shown", shown[0].endswith("PRICE ALERT XYZ long rvol 0.50: crossed AVWAP 100.00, close 100.20"), True)
    check("listed", [plain(x) for x in d.price_alert_lines()], ["  XYZ    long bias  avwap 1x, pdc 1x"])
    check("unalert takes it", plain(d.remove_price_alerts("XYZ")), "removed: XYZ long bias")


def test_nothing_before_934_but_nothing_lost() -> None:
    """A crossing at 9:31 waits; it fires at 9:34 if it still holds."""
    from datetime import datetime, timedelta
    from types import SimpleNamespace as NS
    from zoneinfo import ZoneInfo

    from astor.core.types import BarEvent

    t0 = datetime(2026, 12, 14, 9, 30, tzinfo=ZoneInfo("America/New_York"))

    def bars(*closes):
        return [BarEvent("XYZ", t0 + timedelta(minutes=i), t0 + timedelta(minutes=i + 1), c, c, c, c, 1e3)
                for i, c in enumerate(closes)]

    # long bias, AVWAP 100, ADR 3: the cross is past 100.15
    held = bars(99.8, 100.3, 100.4, 100.3, 100.5)          # 9:30..9:34
    book = PriceAlertBook()
    book.set_bias(parse_alert("XYZ l"))
    got = [[n for _, n, _ in book.on_bar(b, _levels(), NS(avwap=100.0, **_TRADED))] for b in held]
    check("held from 9:31, fires at 9:34", got, [[], [], [], [], ["avwap", "pdc"]])
    faded = bars(99.8, 100.3, 100.4, 99.95, 100.05)
    book = PriceAlertBook()
    book.set_bias(parse_alert("XYZ l"))
    got = [[n for _, n, _ in book.on_bar(b, _levels(), NS(avwap=100.0, **_TRADED))] for b in faded]
    check("faded by 9:34: nothing", got, [[], [], [], [], []])

    book = PriceAlertBook()
    book.add(parse_alert("XYZ > 100"), start=False)
    got = [len(book.on_close("XYZ", b.close, None, None, quiet=b.start.time() < time(9, 34))) for b in held]
    check("a price alert waits the same way", got, [0, 0, 0, 0, 1])


def test_a_level_arms_from_005_adr_away_and_fires_right_at_it() -> None:
    """PL < 11.69, 2026-12-11: nine crossings of a level chopped around.
    ADR 3.00 here, so arming takes a close 0.15 the other side; the
    crossing itself, any close past the level."""
    book = PriceAlertBook()
    book.add(parse_alert("XYZ < 100"), start=False)
    closes = [99.99, 100.05, 99.98, 100.1, 99.9, 100.2, 99.95]
    got = [len(book.on_close("XYZ", c, _levels(), None)) for c in closes]
    check("fires at 99.99; chop inside 0.15 is quiet; from 100.20 it fires again", got,
          [1, 0, 0, 0, 0, 0, 1])
    check("within the band on the far side: not armed", side(parse_alert("XYZ < 100"), 100.1, 100.0, 0.15), None)
    check("past it: armed", side(parse_alert("XYZ < 100"), 100.2, 100.0, 0.15), False)


def test_mute_silences_bias_alerts() -> None:
    from types import SimpleNamespace as NS

    import astor.drivers.live as live
    from astor.drivers.live import LiveDriver

    d = LiveDriver.__new__(LiveDriver)
    d.price_alerts, d._subs, d._pending = PriceAlertBook(), {"XYZ": None}, set()
    d.price_alerts.set_bias(parse_alert("XYZ l"))[0].avwap_armed = True
    scanner = NS(levels={"XYZ": _levels()}, indicators={"XYZ": NS(avwap=100.0, **_TRADED)}, curves={})
    store = NS(record_alert=lambda *a, **k: None, commit=lambda: None)
    bells = []
    keep = live._print_alert
    live._print_alert = lambda text, bell=True: bells.append(("crossed AVWAP" in text, bell))
    try:
        d.muted = True
        d._on_price_alerts(scanner, _bars((100.2, 100.2, 100.2))[0], "run", store)
        d.muted = False
        d.price_alerts.biases["XYZ"].avwap_armed = True
        d._on_price_alerts(scanner, _bars((100.3, 100.3, 100.3))[0], "run", store)
    finally:
        live._print_alert = keep
    check("shown both times, the bell only unmuted", bells, [(True, False), (True, True)])



def test_thin_names_stay_quiet() -> None:
    """Under 50,000 shares or $2m so far: the crossing is used up unfired,
    so the name coming alive later fires no backlog."""
    from types import SimpleNamespace as NS

    from astor.core.price_alerts import thin

    check("floors", [thin(_Ind(1.0, 49_999.0, 9e6)), thin(_Ind(1.0, 60_000.0, 1.9e6)),
                     thin(_Ind(1.0, 50_000.0, 2e6)), thin(None)], [True, True, False, False])
    book = PriceAlertBook()
    book.add(parse_alert("XYZ > 100"), False)
    lv = _levels()
    check("thin: crossed, not fired", book.on_close("XYZ", 101.0, lv, _Ind(99.0, 40_000.0)), [])
    check("traded now, still above: nothing held back", book.on_close("XYZ", 101.0, lv, _Ind(99.0)), [])
    check("not counted", book.alerts[0].fired, 0)
    book.on_close("XYZ", 99.0, lv, _Ind(99.0))
    check("re-armed as usual", len(book.on_close("XYZ", 101.0, lv, _Ind(99.0))), 1)

    w = book.set_bias(parse_alert("XYZ l"))[0]
    w.avwap_armed = True
    thin_ind = NS(avwap=100.0, cum_volume=100_000.0, cum_vol_price=1e6)
    check("bias, thin: nothing", book.on_bar(_bars((100.2, 100.2, 100.2))[0], lv, thin_ind), [])
    check("used up", (w.avwap_armed, w.fired), (False, {}))


def test_add_with_a_bias() -> None:
    """`add ASYS l`: the symbol, and its bias; a list stays a list."""
    from astor.cli import split_add

    check("bias", split_add("asys l"), (["ASYS"], [AlertSpec("ASYS", "bias", ">")]))
    check("bias and a level", split_add("META s, < 640")[1],
          [AlertSpec("META", "bias", "<"), AlertSpec("META", "price", "<", price=640.0)])
    check("symbols", [split_add(r) for r in ("AAPL MSFT", "AAPL,S", "AAPL, S")],
          [(["AAPL", "MSFT"], []), (["AAPL", "S"], []), (["AAPL", "S"], [])])
    raises("a bad alert, not a symbol list", split_add, "ASYS > foo")

def test_session_plan_logged_and_where_it_ended() -> None:
    """Each change to the plan a row in session_log; session_plan reads
    where the day ended: KRMN watched then dropped, XE's bias flipped and
    one of its alerts taken off, the sleep corrected."""
    import tempfile
    from datetime import date, datetime
    from pathlib import Path
    from types import SimpleNamespace as NS
    from zoneinfo import ZoneInfo

    from astor.core.store import TriggerStore
    from astor.drivers.live import LiveDriver

    store = TriggerStore(Path(tempfile.mkdtemp()) / "t.db")
    store.start_run("run", "live", {"session": "2026-12-21"})
    d = LiveDriver.__new__(LiveDriver)
    d.price_alerts, d._subs, d._pending, d.muted = PriceAlertBook(), {"XE": None}, set(), False
    d.session, d.plan_store, d.plan_run_id = date(2026, 12, 21), store, "run"
    d.sleep, d.tickers_path = None, None
    scanner = NS(levels={"XE": _levels()}, curves={}, indicators={"XE": NS(
        last_close=99.5, avwap=100.0, session_high=None, session_low=None, **_TRADED)})

    et = ZoneInfo("America/New_York")
    for at, action, sym, value, source in (
        ("09:10", "sleep", None, "6", "file"), ("09:10", "watch", "XE", None, "file"),
        ("11:40", "watch", "KRMN", None, "console"), ("14:30", "unwatch", "KRMN", None, "console"),
    ):
        h, m = map(int, at.split(":"))
        store.record_plan("run", d.session, datetime(2026, 12, 21, h, m, tzinfo=et), action, sym, value, source)
    d.add_price_alert(scanner, parse_alert("XE l"), "file")
    d.add_price_alert(scanner, parse_alert("XE > pdh"), "file")
    d.add_price_alert(scanner, parse_alert("XE < pdl"))
    d.add_price_alert(scanner, parse_alert("XE s"))
    d.remove_price_alerts("XE", parse_alert("XE < pdl"))
    d.set_sleep("7.5")
    log = store.conn.execute("SELECT action, symbol, value, source FROM session_log WHERE at > '2026-12-21T09:30' "
                             "AND symbol IS NOT 'KRMN' ORDER BY id").fetchall()
    check("the driver's changes, as made", log, [
        ("bias", "XE", "long", "file"), ("alert", "XE", "> pdh", "file"), ("alert", "XE", "< pdl", "console"),
        ("bias", "XE", "short", "console"), ("unalert", "XE", "< pdl", "console"), ("sleep", None, "7.5", "console"),
    ])
    plan = store.conn.execute("SELECT session, symbol, watched, bias, alerts, sleep FROM session_plan").fetchall()
    check("where it ended", plan, [
        ("2026-12-21", "KRMN", 0, None, None, 7.5),
        ("2026-12-21", "XE", 1, "short", "> pdh", 7.5),
    ])
    d.remove_price_alerts("XE")
    check("unalert all: the bias goes too", store.conn.execute(
        "SELECT bias, alerts FROM session_plan WHERE symbol = 'XE'").fetchone(), (None, None))
    d.plan_store = None
    check("no store: nothing written, nothing in the way", d.add_price_alert(scanner, parse_alert("XE g2r")).startswith("alert set"), True)


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main() -> None:
    for fn in TESTS:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(TESTS)} tests passed.")


if __name__ == "__main__":
    main()
