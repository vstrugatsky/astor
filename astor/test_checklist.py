"""Trader's Mate's checklist: the four items, the score, the ETF column.

Run: python -m astor.test_checklist
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, time
from types import SimpleNamespace as NS

from astor.core import checklist as tm
from astor.core.types import VolumeCurve


def check(label: str, got, want) -> None:
    assert got == want, f"{label}: expected {want}, got {got}"


# 199 closes at 100: both MAs land at (100 * (n-1) + price) / n
FLAT = [100.0] * 199


def _oks(items):
    return [i.ok for i in items]


def test_long_passes_above_everything() -> None:
    snap = tm.Snapshot("NVDA", 110.0, avwap=108.0, closes=FLAT)
    check("all three", _oks(tm.evaluate(snap, "long")), [True, True, True])
    check("a short fails them all", _oks(tm.evaluate(snap, "short")), [False, False, False])


def test_short_mirrors_long() -> None:
    snap = tm.Snapshot("ANT", 90.0, avwap=92.0, closes=FLAT)
    check("all three, reversed", _oks(tm.evaluate(snap, "short")), [True, True, True])


def test_level_with_it_is_not_past_it() -> None:
    snap = tm.Snapshot("X", 100.0, avwap=100.0, closes=FLAT)
    check("long: none pass", _oks(tm.evaluate(snap, "long")), [False, False, False])
    check("short: none pass", _oks(tm.evaluate(snap, "short")), [False, False, False])


def test_ma_includes_todays_price_like_the_alerts() -> None:
    check("ma50", tm.moving_average(FLAT, 50, 150.0), (100 * 49 + 150) / 50)
    check("ma200 needs 199 prior closes", tm.moving_average(FLAT[:198], 200, 150.0), None)


def test_before_the_open_and_a_short_history_are_na() -> None:
    snap = tm.Snapshot("NEW", 110.0, closes=[100.0] * 60)  # no AVWAP; 60 closes
    items = tm.evaluate(snap, "long")
    check("avwap, 200ma n/a; 50ma judged", _oks(items), [None, True, None])
    c = tm.build("long", snap)
    check("a long's MAs aren't scored, nor n/a in play", (c.passed, c.judged), (0, 0))


def _plain(lines: list[str]) -> list[str]:
    import re
    return [re.sub(r"\x1b\[[0-9;]*m", "", x) for x in lines]


def test_score_over_ticker_and_etf() -> None:
    nvda = tm.Snapshot("NVDA", 110.0, avwap=108.0, closes=FLAT)
    smh = tm.Snapshot("SMH", 99.0, avwap=100.5, closes=FLAT)
    c = tm.build("long", nvda, "SMH", smh)
    check("a long's AVWAP and MAs: shown, not scored", (c.passed, c.judged), (0, 0))
    out = tm.lines(c)
    check("the score up top", "0/0" in out[0], True)
    check("a long: no level row, the rules, then the context",
          [x.split()[1] if x[0] in "✓✗~-" else x.split()[0] for x in _plain(out)[1:]],
          ["SLEEP", "RVOL", "FROM", "LIQUIDITY", "ENTRY", "not", "NVDA", "SMH"])
    check("the context rows: no prices, columns aligned", _plain(out)[-2:],
          ["    NVDA  above AVWAP   above 50MA   above 200MA", "    SMH   below AVWAP   below 50MA   below 200MA"])
    check("the word green on the direction's side, red off it",
          (f"{tm._GREEN}above{tm._RESET} AVWAP" in out[-2], f"{tm._RED}below{tm._RESET} AVWAP" in out[-1]), (True, True))


def test_short_words_say_where_the_price_is() -> None:
    snap = tm.Snapshot("ANT", 90.0, avwap=92.0, closes=FLAT)
    line = _plain(tm.lines(tm.build("short", snap)))[2]
    check("a passing short reads 'below'", line, "✓ AVWAP       below 92.00")


def test_liquidity_scores_one_half_or_none() -> None:
    """Over $30M and over 1M shares a day: 1; one of them: half; neither:
    0 -- in the tape's terms, IBKR's ADV over 0.8, shares over the average
    close. Thin names won 24% over the year, the rest 37% (2026-12-22)."""
    liq = tm.liquidity(24e6 * 1.01, [10.0] * 30)
    check("IBKR's $24.2M is the tape's $30.3M", round(liq.dollars / 1e6, 1), 30.3)
    check("over a $10 average: 3.03M shares", round(liq.shares / 1e6, 2), 3.03)
    check("the last 14 closes", round(tm.liquidity(8e6, [1.0] * 30 + [2.0] * 14).shares), 5_000_000)
    check("no ADV or no closes: unknown", (tm.liquidity(0, [10.0]), tm.liquidity(5e6, [])), (None, None))
    for adv, close, points in ((40e6, 20.0, 1.0), (40e6, 60.0, 0.5), (8e6, 2.0, 0.5), (8e6, 20.0, 0.0)):
        check(f"${adv / 1e6:g}M at ${close:g}", tm.liquidity(adv, [close] * 14).points, points)

    snap = tm.Snapshot("KDK", 1.4, avwap=1.38, closes=FLAT,
                       liquidity=tm.liquidity(8e6, [1.4] * 14))
    c = tm.build("short", snap)
    check("half a point, one more judged", (c.passed - tm.build("short", replace(snap, liquidity=None)).passed,
                                             c.judged), (0.5, 2))
    liq = [x for x in tm.lines(c) if "LIQUIDITY" in x]
    check("one line, half in yellow", (len(liq), liq[0].startswith("\033[33m~"), _plain(liq)[0]),
          (1, True, "~ LIQUIDITY   $10.0M and 7.1M shares a day -- under $30M: thin names won 24%"))
    for adv, close, mark, tail in ((40e6, 20.0, "\033[32m✓", "shares a day"),
                                   (8e6, 20.0, "\033[31m✗", "under $30M and 1M shares: thin names won 24%")):
        line = next(x for x in tm.lines(tm.build("short", replace(snap, liquidity=tm.liquidity(adv, [close] * 14))))
                    if "LIQUIDITY" in x)
        check(f"${adv / 1e6:g}M at ${close:g}", (line.startswith(mark), _plain([line])[0].endswith(tail)), (True, True))
    check("kept in the record", tm.record(c)["liquidity"], {"dollars": 10_000_000, "shares": 7_142_857, "points": 0.5})
    unknown = tm.build("short", replace(snap, liquidity=None))
    check("unknown: n/a, not judged", ("n/a" in next(x for x in tm.lines(unknown) if "LIQUIDITY" in x), unknown.judged), (True, 1))


def test_no_etf_says_so() -> None:
    c = tm.build("long", tm.Snapshot("ANT", 1.0), etf_problem="no ETF for ANT -- 'etf ANT ETF' to set one")
    check("the problem shown", "no ETF for ANT" in tm.lines(c)[-1], True)


def test_universe_etf_column() -> None:
    text = "# header\nNVDA SMH\nAA\n\nAAPL  # mega cap\n"
    check("parsed", tm.parse_etfs(text), {"NVDA": "SMH"})
    out = tm.set_etf(text, "aapl", "qqq")
    check("rewritten, comment kept, sorted", out.splitlines(),
          ["# header", "", "AA", "AAPL qqq  # mega cap", "NVDA smh"])
    out = tm.set_etf(out, "NVDA", "SOXX")
    check("changed", tm.parse_etfs(out)["NVDA"], "SOXX")
    out = tm.set_etf(out, "ANT", "IWM")
    check("added in its place", out.splitlines()[2:], ["AA", "AAPL qqq  # mega cap", "ANT iwm", "NVDA soxx"])
    check("an unsorted file comes out sorted", tm.set_etf("ZTO\nXRX\nBTC\n", "CAT", "XLI"),
          "BTC\nCAT xli\nXRX\nZTO\n")


def test_class_shares_in_ibkrs_spelling() -> None:
    check("valid either way", (tm.valid_symbol("MOG.A"), tm.valid_symbol("MOG A")), (True, True))
    check("keyed as IBKR spells it", tm.parse_etfs("MOG.A shld\n"), {"MOG A": "SHLD"})
    out = tm.set_etf("MOG.A\nNVDA smh\n", "MOG A", "SHLD")
    check("saved with the dot, its line replaced", out, "MOG.A shld\nNVDA smh\n")
    from astor.cli import _correl_args
    check("correl", _correl_args("mog.a ITA,SHLD"), ("MOG A", ["ITA", "SHLD"]))


def test_warm_cache_reads_the_etf_as_a_symbol() -> None:
    """warm-cache splits universe.txt on whitespace: the ETF is warmed too,
    so its daily closes are on disk for the MAs."""
    from astor.cli import split_symbols

    check("both", split_symbols("AA\nNVDA SMH\n"), ["AA", "NVDA", "SMH"])


def _walk(rets, start=100.0):
    out = [start]
    for r in rets:
        out.append(out[-1] * (1 + r))
    return out


WIGGLE = [0.01, -0.02, 0.015, -0.005, 0.03, -0.01] * 10  # 60 returns


def test_correl_on_returns_not_prices() -> None:
    same = _walk(WIGGLE)
    double = _walk([2 * r for r in WIGGLE])
    mirror = _walk([-r for r in WIGGLE])
    out = tm.correlations({"ORCL": same, "IGV": double, "SH": mirror, "FLAT": [50.0] * 61}, "ORCL", ["SH", "IGV", "FLAT"])
    check("best first, flat last", [k.candidate for k in out], ["IGV", "SH", "FLAT"])
    check("twice the moves is still +1", round(out[0].r, 6), 1.0)
    check("the mirror is -1", round(out[1].r, 6), -1.0)
    check("flat has no r", out[2].r, None)
    check("60 days", out[0].days, 60)


def test_correl_lines_up_from_the_latest_close() -> None:
    orcl = _walk(WIGGLE)
    # a recent listing: only the last 30 closes, the same days as ORCL's last 30
    (k,) = tm.correlations({"ORCL": orcl, "NEW": orcl[-30:]}, "ORCL", ["NEW"])
    check("29 days in common, r = 1", (k.days, round(k.r, 6)), (29, 1.0))
    check("halves of 14 and 15: too short", (k.older, k.recent), (None, None))
    (k,) = tm.correlations({"ORCL": orcl, "TINY": orcl[-10:]}, "ORCL", ["TINY"])
    check("too few days: n/a", (k.r, k.days), (None, 9))
    (k,) = tm.correlations({"ORCL": orcl}, "ORCL", ["NONE"])
    check("no closes: n/a", (k.r, k.days), (None, 0))


def test_correl_halves_catch_a_one_time_link() -> None:
    """Moving together in the recent half only: the whole window reads a
    middling r, the halves say where it came from."""
    orcl = _walk(WIGGLE)
    peer = _walk([-r for r in WIGGLE[:30]] + WIGGLE[30:])  # opposite, then in step
    (k,) = tm.correlations({"ORCL": orcl, "PEER": peer}, "ORCL", ["PEER"])
    check("recent half: in step", round(k.recent, 6), 1.0)
    check("older half: opposite", round(k.older, 6), -1.0)
    check("all: in between", k.older < k.r < k.recent, True)
    out = tm.correl_lines("ORCL", [k], None)
    check("a column per half", out[1].split(), ["all", "older", "recent"])


def test_correl_args() -> None:
    from astor.cli import _correl_args

    check("comma list", _correl_args("orcl QQQ,IGV, WGMI"), ("ORCL", ["QQQ", "IGV", "WGMI"]))
    check("itself and repeats dropped", _correl_args("ORCL ORCL QQQ QQQ"), ("ORCL", ["QQQ"]))
    check("no candidates", _correl_args("ORCL"), None)
    check("junk", _correl_args("ORCL $$$"), None)


def test_sleep_scores_one_half_or_none() -> None:
    snap = tm.Snapshot("NVDA", 110.0, avwap=108.0, closes=FLAT)
    for sleep, score, color, mark in ((7.0, "1/1", "\033[32m", "✓"), (6.5, "0.5/1", "\033[33m", "~"),
                                      (6.0, "0.5/1", "\033[33m", "~"), (5.9, "0/1", "\033[31m", "✗")):
        c = tm.build("long", snap, sleep=sleep)
        check(f"{sleep}: score", c.score, score)
        line = tm.lines(c)[1]
        check(f"{sleep}: first under the score", (line.startswith(color), _plain([line])[0]),
              (True, f"{mark} SLEEP       slept {sleep:g}"))
    c = tm.build("long", snap)
    check("none: not judged", (c.score, _plain(tm.lines(c))[1]), ("0/0", "- SLEEP       n/a"))
    check("kept in the record", tm.record(tm.build("long", snap, sleep=6.5))["sleep"], 6.5)


def test_the_session_opens_with_last_nights_sleep() -> None:
    """Green from 7, yellow from 6, red under: printed once, above the
    first prompt -- after the command list, where it isn't buried."""
    for sleep, color, words in ((7.5, "\033[32m", "rested"), (6.5, "\033[33m", "a bit short"),
                                (6.0, "\033[33m", "a bit short"), (5.5, "\033[31m", "under 6")):
        line = tm.sleep_briefing(sleep)
        check(f"{sleep}", (line.startswith("\033[1m" + color), f"Slept {sleep:g} -- {words}" in line), (True, True))

    import contextlib
    import io

    import astor.cli as cli
    from astor.drivers import console_io

    def opening(sleep):
        async def prompt(loop, text):
            return "quit"

        keep, console_io.prompt = console_io.prompt, prompt
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                asyncio.run(cli._live_console(NS(session="2026-12-22", symbol_count=lambda: 0, sleep=sleep),
                                              None, "run", None, 0))
        finally:
            console_io.prompt = keep
        return out.getvalue()

    text = opening(5.5)
    check("after the command list", text.index("Commands:") < text.index("Slept 5.5"), True)
    check("none: nothing", "Slept" in opening(None), False)


def test_tickers_file() -> None:
    from astor.core.price_alerts import AlertSpec
    from astor.core.session_file import parse_tickers_file

    f, errors = parse_tickers_file(
        "# Monday\nsleep 6.5\nwatch TSAT, XE,ASTS\nwatch brk.b\nlong AGLT, ONDS\nshort PRGS\n"
        "alert NVDA > 150\nalert META s, < 640\n"
    )
    check("no problems", errors, [])
    check("sleep", f.sleep, 6.5)
    check("watch lines add up", f.watch, ["TSAT", "XE", "ASTS", "BRK B"])
    check("biases, then alerts, in file order", f.alerts, [
        AlertSpec("AGLT", "bias", ">"), AlertSpec("ONDS", "bias", ">"), AlertSpec("PRGS", "bias", "<"),
        AlertSpec("NVDA", "price", ">", price=150.0), AlertSpec("META", "bias", "<"),
        AlertSpec("META", "price", "<", price=640.0),
    ])
    check("everything watched", f.symbols, ["TSAT", "XE", "ASTS", "BRK B", "AGLT", "ONDS", "PRGS", "NVDA", "META"])


def test_tickers_file_problems() -> None:
    from astor.core.session_file import parse_tickers_file

    def errs(text):
        return parse_tickers_file(text)[1]

    check("no sleep: said", errs("watch XE\n")[0].startswith("no sleep score"), True)
    for bad in ("3.9", "10.5", "7.25", "seven", ""):
        (e,) = errs(f"sleep {bad}\n")
        check(f"sleep '{bad}' refused", e.startswith("line 1"), True)
    check("4 and 10 are in", [parse_tickers_file(f"sleep {v}\n")[0].sleep for v in ("4", "10", "9.5")], [4.0, 10.0, 9.5])
    check("sleep twice", errs("sleep 7\nsleep 8\n"), ["line 2 'sleep 8': sleep given twice"])
    check("long and short both", errs("sleep 7\nlong XE\nshort XE\n"), ["line 3 'short XE': XE is already long (line 2)"])
    check("a plain symbol line", "not one of sleep" in errs("sleep 7\nTSAT, XE\n")[0], True)
    check("a bad ticker", "$$ isn't a ticker" in errs("sleep 7\nwatch XE, $$\n")[0], True)
    check("an empty list", "needs a comma-separated" in errs("sleep 7\nwatch\n")[0], True)
    f, e = parse_tickers_file("sleep 7\nwatch XE\nalert AMD >\nwatch ANT\n")
    check("a bad line skipped, the rest read", (f.watch, len(e)), (["XE", "ANT"], 1))


def test_sleep_command() -> None:
    import tempfile
    from pathlib import Path

    from astor.core.session_file import parse_tickers_file, set_sleep

    check("rewritten in place, comment kept", set_sleep("watch XE\nsleep 6  # rough\n", 7.5),
          "watch XE\nsleep 7.5  # rough\n")
    check("added first", set_sleep("# sleep 7.5 <- fill in\nwatch XE\n", 8).splitlines()[0], "sleep 8")

    d = _driver({})
    check("none yet", d.set_sleep(""), "No sleep score -- 'sleep N' (4 to 10) to set one.")
    d.tickers_path = None
    first, briefing = d.set_sleep("6.5").split("\n")
    check("no file: this session only", first.endswith("this session only: no --tickers-file to save it in"), True)
    check("and the opening line follows", briefing, "  " + tm.sleep_briefing(6.5))
    check("refused", (d.set_sleep("11"), d.sleep), ("sleep 11 isn't from 4 to 10", 6.5))
    with tempfile.TemporaryDirectory() as tmp:
        d.tickers_path = Path(tmp, "tickers.txt")
        d.tickers_path.write_text("watch XE\nlong ONDS\n")
        check("set and saved", d.set_sleep("7"),
              f"Sleep 7 (was 6.5), saved in {d.tickers_path}\n  {tm.sleep_briefing(7)}")
        f, errors = parse_tickers_file(d.tickers_path.read_text())
        check("the file reads back", (f.sleep, f.watch, errors), (7.0, ["XE"], []))
    check("shown", d.set_sleep(" "), f"Sleep 7: the checklist's ninth item.\n  {tm.sleep_briefing(7)}")


def test_replay_reads_both_formats() -> None:
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace

    from astor.cli import parse_symbols

    with tempfile.TemporaryDirectory() as d:
        new, old = Path(d, "tickers.txt"), Path(d, "universe.txt")
        new.write_text("sleep 7\nwatch XE, brk.b\nshort PRGS\nalert NVDA > 150\n")
        old.write_text("AA\nNVDA SMH\n# skip\n")
        check("keywords", parse_symbols(SimpleNamespace(tickers_file=str(new), tickers="")), ["XE", "BRK B", "PRGS", "NVDA"])
        check("plain", parse_symbols(SimpleNamespace(tickers_file=str(old), tickers="")), ["AA", "NVDA", "SMH"])


# -- the driver ---------------------------------------------------------------

def _driver(etfs: dict[str, str]):
    from astor.drivers.live import LiveDriver

    d = LiveDriver.__new__(LiveDriver)
    d.etfs, d._snapshots, d._pending = etfs, {}, set()
    d.sleep = None
    d._subs = {"NVDA": object(), "SMH": object()}
    d._stock_types = {"NVDA": "COMMON", "SMH": "ETF"}
    return d


def _scanner():
    levels = {s: NS(closes=tuple(FLAT), prev_close=100.0, adv=4e9) for s in ("NVDA", "SMH")}
    ind = {
        "NVDA": NS(last_close=110.0, session_open=105.0, avwap=108.0, session_high=111.0, session_low=104.0,
                   cum_volume=2e6, last_bar_start=datetime(2026, 12, 23, 10, 0)),
        "SMH": NS(last_close=99.0, session_open=101.0, avwap=100.5, session_high=102.0, session_low=98.5,
                  cum_volume=1e6, last_bar_start=datetime(2026, 12, 23, 10, 0)),
    }
    # NVDA at twice its usual volume by 10:00; SMH without a curve: RVOL n/a
    curves = {"NVDA": VolumeCurve("NVDA", 20, {time(10, 0): 1e6})}
    return NS(levels=levels, indicators=ind, curves=curves)


def _untimed(c: tm.Checklist) -> tm.Checklist:
    """The driver's checklist without the wall clock's entry-time item."""
    assert c.at is not None, "the driver stamps the entry's minute"
    return replace(c, at=None)


def test_driver_judges_both_from_the_scanner() -> None:
    c = _untimed(asyncio.run(_driver({"NVDA": "SMH"}).checklist(_scanner(), "NVDA", "long")))
    check("in play 2 of 2, and liquid: 3/3", (c.etf, c.passed, c.judged), ("SMH", 3, 3))
    check("the price kept for the record", c.price, 110.0)


def test_driver_adds_the_sessions_sleep() -> None:
    d = _driver({"NVDA": "SMH"})
    d.sleep = 6.5
    c = _untimed(asyncio.run(d.checklist(_scanner(), "NVDA", "long")))
    check("3 + half for sleep: 3.5/4", c.score, "3.5/4")


def test_console_shows_the_warnings_under_the_checklist() -> None:
    import contextlib
    import io

    from astor.cli import _show_checklist

    snap = tm.Snapshot("NVDA", 110.0, avwap=108.0, closes=FLAT)

    async def checklist(scanner, symbol, direction):
        return tm.build(direction, snap)

    async def warns(scanner, store, symbol, direction):
        return ["✗ long is negative today: −0.90R -- KRMN −1.00R"]

    async def broken(*a):
        raise RuntimeError("no IBKR")

    for label, d, want in (
        ("both", NS(checklist=checklist, day_warnings=warns), (True, 1, "negative today")),
        ("warnings fail: the checklist still", NS(checklist=checklist, day_warnings=broken), (True, 0, "warnings unavailable")),
        ("checklist fails: the warnings still", NS(checklist=broken, day_warnings=warns), (False, 1, "negative today")),
    ):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            checked, warnings = asyncio.run(_show_checklist(d, None, None, "NVDA", "long"))
        check(label, (checked is not None, len(warnings), want[2] in out.getvalue()), (want[0], want[1], True))


def test_driver_without_an_etf_judges_alone() -> None:
    c = _untimed(asyncio.run(_driver({}).checklist(_scanner(), "NVDA", "long")))
    check("in play 2 of 2, and liquid", (c.passed, c.judged), (3, 3))
    check("and says why", "etf NVDA ETF" in c.etf_problem, True)


def test_an_etf_mapped_to_itself_is_judged_alone() -> None:
    c = _untimed(asyncio.run(_driver({"SMH": "SMH"}).checklist(_scanner(), "SMH", "short")))
    check("a short's AVWAP, and liquid, no complaint", (c.passed, c.judged, c.etf_problem), (2, 2, ""))


def test_etf_without_one_shows_the_current() -> None:
    d = _driver({"NVDA": "SMH", "AMD": "SMH"})
    check("set", d.etf_of("NVDA"), "NVDA -> SMH")
    check("an ETF", d.etf_of("SMH"), "SMH: no ETF of its own; it's the ETF for 2 tickers")
    check("unset", d.etf_of("ORCL"), "ORCL: no ETF -- 'etf ORCL ETF' to set one")


def test_warning_names_only_unmapped_and_not_etfs() -> None:
    d = _driver({"NVDA": "SMH"})
    w = d.etf_warning(["NVDA", "SMH", "ANT", "FRVO"])
    check("names ANT and FRVO", "ANT, FRVO" in w, True)
    check("not NVDA or SMH", ("NVDA" in w, "SMH," in w), (False, False))
    check("nothing to say", d.etf_warning(["NVDA"]), None)


def test_entry_time() -> None:
    snap = tm.Snapshot("NVDA", 110.0, 105.0, [100.0] * 199)
    base = tm.build("long", snap)
    for at, points, mark in ((time(9, 40), 0, "✗ ENTRY TIME  09:40 ET, before 9:55"), (time(9, 55), 1, "✓ ENTRY TIME  09:55 ET"),
                             (time(14, 0), 1, "✓ ENTRY TIME  14:00 ET"), (time(8, 0), None, "- ENTRY TIME  n/a"),
                             (time(16, 0), None, "- ENTRY TIME  n/a")):
        c = tm.build("long", snap, at=at)
        got = (c.entry_points, c.passed - base.passed, c.judged - base.judged, next(x for x in _plain(tm.lines(c)) if "ENTRY TIME" in x).startswith(mark))
        check(f"{at}", got, (points, points or 0, points is not None, True))
    check("early fails, no point off: 0/1", tm.build("long", snap, at=time(9, 31)).score, "0/1")
    check("kept in the record", {k: tm.record(tm.build("long", snap, at=time(9, 40)))[k] for k in ("at", "entry_points")},
          {"at": "09:40", "entry_points": 0.0})



def test_avwap_scores_for_a_short_only_and_mas_never() -> None:
    snap = tm.Snapshot("NVDA", 110.0, avwap=108.0, closes=FLAT)
    long, short = tm.evaluate(snap, "long"), tm.evaluate(snap, "short")
    check("long: nothing scored", [i.scored for i in long], [False, False, False])
    check("short: AVWAP only", [i.scored for i in short], [True, False, False])
    check("still judged, for the record", _oks(long), [True, True, True])
    out = tm.lines(tm.build("short", snap))
    check("a short's AVWAP after sleep, marked", _plain(out)[2], "✗ AVWAP       above 108.00")
    check("below, all three, the AVWAP again", (_plain(out)[-1], "50MA" in out[2]),
          ("    NVDA  above AVWAP   above 50MA   above 200MA", False))
    check("a short: above is red", f"{tm._RED}above{tm._RESET} 50MA" in out[-1], True)
    check("under a 'not scored' line", "not scored" in out[-2], True)
    check("the record says what counted", tm.record(tm.build("short", snap))["scored"], ["avwap"])
    etf = tm.build("short", snap, "SMH", tm.Snapshot("SMH", 99.0, avwap=100.5, closes=FLAT)).etf_items
    check("the ETF's AVWAP: shown, not scored", ([i.scored for i in etf], etf[0].ok), ([False, False, False], True))


def test_in_play_for_a_long() -> None:
    """RVOL at the AVT floor for the ADV; under 5% above the open. A long's
    only, the ticker's only."""
    base = dict(price=104.0, session_open=100.0, rvol=1.3, rvol_floor=1.3)
    for label, kw, oks in (
        ("at the floor, +4%: both", {}, [True, True]),
        ("under the floor", {"rvol": 1.29}, [False, True]),
        ("+5.0%: extended", {"price": 105.0}, [True, False]),
        ("below the open passes", {"price": 97.0}, [True, True]),
        ("before the open: n/a", {"session_open": None, "rvol": None}, [None, None]),
    ):
        c = tm.build("long", tm.Snapshot("NVDA", **(base | kw)))
        check(label, [i.ok for i in c.move_items], oks)
        check(f"{label}: scored", (c.passed, c.judged), (oks.count(True), 2 - oks.count(None)))
    c = tm.build("long", tm.Snapshot("NVDA", **(base | {"rvol": 0.9, "price": 106.0})))
    out = _plain(tm.lines(c))
    check("RVOL line", out[2], "✗ RVOL        0.90, under 1.3: low-RVOL longs won 25%")
    check("open line", out[3], "✗ FROM OPEN   +6.0%: longs 5%+ above the open won 2 of 22")
    check("recorded", {k: tm.record(c)[k] for k in ("move_items", "rvol")},
          {"move_items": {"rvol": False, "open5": False}, "rvol": 0.9})
    short = tm.build("short", tm.Snapshot("NVDA", **base))
    check("not for a short", (short.move_items, any("RVOL" in x for x in tm.lines(short))), ([], False))


def test_driver_reads_rvol_from_the_curve() -> None:
    c = _untimed(asyncio.run(_driver({}).checklist(_scanner(), "NVDA", "long")))
    rvol, open5 = c.move_items
    check("2x by 10:00, ADV $4B: floor 1.3", (rvol.value, rvol.level, rvol.ok), (2.0, 1.3, True))
    check("110 on a 105 open: +4.8%", (round(open5.value, 1), open5.ok), (4.8, True))


def test_adr_note_for_a_long_only() -> None:
    d = _driver({})
    d._stock_types["NVDA"] = "ADR"
    long = _untimed(asyncio.run(d.checklist(_scanner(), "NVDA", "long")))
    short = _untimed(asyncio.run(d.checklist(_scanner(), "NVDA", "short")))
    plain = _plain(tm.lines(long))
    note = [x for x in plain if "ADR longs" in x]
    check("an ADR long gets the note", (long.adr, len(note)), (True, 1))
    check("...below 'not scored'", plain.index(note[0]) > plain.index(next(x for x in plain if "not scored" in x)), True)
    check("...and doesn't move the score", (long.passed, long.judged),
          (_untimed(asyncio.run(_driver({}).checklist(_scanner(), "NVDA", "long"))).passed,
           _untimed(asyncio.run(_driver({}).checklist(_scanner(), "NVDA", "long"))).judged))
    check("kept in the record", tm.record(long)["adr"], True)
    check("not for a short", (short.adr, any("ADR" in x for x in _plain(tm.lines(short)))), (None, False))
    common = _untimed(asyncio.run(_driver({}).checklist(_scanner(), "NVDA", "long")))
    check("a common stock: no note", (common.adr, any("ADR" in x for x in _plain(tm.lines(common)))), (False, False))


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main() -> None:
    for fn in TESTS:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(TESTS)} tests passed.")


if __name__ == "__main__":
    main()

