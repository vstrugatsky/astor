"""Price alerts: parsing, and which closes fire them, on hand-built input.

uv run python -m astor.test_price_alerts
"""

from __future__ import annotations

from datetime import date

from astor.core.order_entry import CommandError
from astor.core.price_alerts import (
    AlertSpec,
    PriceAlertBook,
    parse_alert,
    reference,
    side,
)
from astor.core.types import DailyLevels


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
    def __init__(self, avwap):
        self.avwap = avwap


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
                 indicators={"XYZ": NS(last_close=151.0, avwap=150.0)})

    def plain(t):
        return re.sub(r"\x1b\[[0-9;]*m", "", t)

    out = plain(d.add_price_alert(scanner, parse_alert("XYZ > 150")))
    check("already over", out, "alert set: XYZ > 150.00 -- now 151.00 vs 150.00, already there: fires after a close back across")
    check("starts on the true side", d.price_alerts.alerts[0].last, True)
    out = plain(d.add_price_alert(scanner, parse_alert("PRE > 150")))
    check("pre-market: from the prior close", (out.endswith("now 148.00 vs 150.00"), d.price_alerts.alerts[1].last), (True, False))
    check("not watched", d.add_price_alert(scanner, parse_alert("ABC > 1")), "ABC isn't on the watchlist -- 'add ABC' first.")
    check("ma without closes", d.add_price_alert(scanner, parse_alert("XYZ > ma50")), "XYZ has 0 daily closes -- not enough for ma50.")


def test_alerts_file() -> None:
    from astor.core.price_alerts import parse_alert_file

    specs, errors = parse_alert_file(
        "# nightly prep\nNVDA > 150\n\nqcom < 200   # under the base\nNVDA g2r\nNVDA > 50ma\nAMD >\n"
    )
    check("one a line, comments and blanks skipped", specs, [
        AlertSpec("NVDA", "price", ">", price=150.0), AlertSpec("QCOM", "price", "<", price=200.0),
        AlertSpec("NVDA", "g2r", "<"), AlertSpec("NVDA", "ma", ">", ma=50),
    ])
    check("a bad line named, not fatal", len(errors) == 1 and errors[0].startswith("line 7 'AMD >'"), True)


def test_mute_silences_price_alerts() -> None:
    from datetime import datetime
    from types import SimpleNamespace as NS
    from zoneinfo import ZoneInfo

    import astor.drivers.live as live
    from astor.drivers.live import LiveDriver

    d = LiveDriver.__new__(LiveDriver)
    d.price_alerts, d._subs, d._pending = PriceAlertBook(), {"XYZ": None}, set()
    d.price_alerts.add(parse_alert("XYZ > 150"), False)
    scanner = NS(levels={"XYZ": _levels()}, indicators={})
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


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main() -> None:
    for fn in TESTS:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(TESTS)} tests passed.")


if __name__ == "__main__":
    main()
