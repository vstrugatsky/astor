"""The `trades` report's pairing of fills into round trips, and matching of
original stops.

uv run python -m astor.test_trade_log
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from astor.core.trade_log import Fill, attach_stops, round_trips

ET = ZoneInfo("America/New_York")
OPEN = datetime(2026, 10, 19, 9, 30, tzinfo=ET)
REG = "U7654329"


def at(minute: int) -> datetime:
    return OPEN + timedelta(minutes=minute)


def check(label: str, got, want) -> None:
    assert got == want, f"{label}: expected {want}, got {got}"


def test_a_short_round_trip() -> None:
    [t] = round_trips([
        Fill(at(32), "ARQT", REG, -200, 30.25, 1.0),
        Fill(at(36), "ARQT", REG, 200, 30.24, 1.1),
    ])
    check("short", (t.direction, t.shares, t.entry, t.exit), ("short", 200, 30.25, 30.24))
    check("times", (t.opened_at, t.closed_at), (at(32), at(36)))
    check("P&L net of commissions", round(t.pnl, 2), round(200 * 0.01 - 2.1, 2))


def test_adds_and_partial_exits_stay_in_one_trade() -> None:
    [t] = round_trips([
        Fill(at(1), "XYZ", REG, 100, 10.0),
        Fill(at(2), "XYZ", REG, 100, 11.0),   # add
        Fill(at(3), "XYZ", REG, -50, 12.0),   # partial
        Fill(at(4), "XYZ", REG, -150, 13.0),  # the rest
    ])
    check("averages", (t.entry, t.exit, t.shares), (10.5, 12.75, 200))
    check("closed at the last fill", t.closed_at, at(4))


def test_back_to_flat_then_again_is_two_trades() -> None:
    trades = round_trips([
        Fill(at(1), "CCXI", REG, 500, 10.83),
        Fill(at(8), "CCXI", REG, -500, 10.71),   # stopped out
        Fill(at(14), "CCXI", REG, 500, 10.77),   # re-entry
    ])
    check("two trades", len(trades), 2)
    check("the second is open", (trades[1].is_open, trades[1].entry), (True, 10.77))


def test_a_fill_through_zero_closes_and_opens() -> None:
    long, short = round_trips([Fill(at(1), "XYZ", REG, 100, 10.0), Fill(at(2), "XYZ", REG, -300, 11.0, 3.0)])
    check("long closed on 100", (long.exited, long.exit, long.closed_at), (100, 11.0, at(2)))
    check("short opened on 200", (short.direction, short.shares, short.entry), ("short", 200, 11.0))
    check("commission split by shares", (round(long.commission, 2), round(short.commission, 2)), (1.0, 2.0))


def test_a_position_from_an_earlier_day() -> None:
    [t] = round_trips([Fill(at(5), "NVDA", REG, -100, 200.0)], start={("NVDA", REG): 100})
    check("carried, closed today", (t.carried, t.opened_at, t.closed_at), (100, None, at(5)))
    check("no P&L without the entry", t.pnl, None)


def test_stops_from_the_entry_or_else_track_trail() -> None:
    trades = round_trips([
        Fill(at(30), "CSIQ", REG, -600, 9.54), Fill(at(50), "CSIQ", REG, 600, 9.56),
        Fill(at(60), "BE", REG, 100, 50.0), Fill(at(90), "BE", REG, -100, 51.0),
    ])
    attach_stops(trades, [
        {"time": at(29), "symbol": "CSIQ", "account": REG, "stop": 9.59, "source": "enter"},
        {"time": at(35), "symbol": "CSIQ", "account": REG, "stop": 9.70, "source": "track/trail"},
        {"time": at(70), "symbol": "BE", "account": REG, "stop": 49.0, "source": "track/trail"},
        {"time": at(75), "symbol": "BE", "account": REG, "stop": 49.5, "source": "track/trail"},
    ])
    check("the entry's stop wins", trades[0].stop, 9.59)
    check("else the first track/trail one", trades[1].stop, 49.0)
    check("R off the original stop: +1 a share on 1 of risk", round(trades[1].pnl_r, 2), 1.0)


def test_rvol_at_entry_uses_the_bars_closed_before_it() -> None:
    from datetime import time

    from astor.core.trade_log import entry_rvol
    from astor.core.types import BarEvent, VolumeCurve

    bars = [
        BarEvent("XYZ", at(i), at(i + 1), 10, 10, 10, 10, 1000.0) for i in range(5)
    ]
    curve = VolumeCurve("XYZ", 20, {time(9, 30 + i): 500.0 * (i + 1) for i in range(5)})
    [t] = round_trips([Fill(at(3) + timedelta(seconds=20), "XYZ", REG, 100, 10.0)])
    # 09:33:20: bars 09:30-09:32 have closed -- 3,000 shares against 1,500
    check("RVOL at entry", entry_rvol(t, bars, curve), 2.0)
    [early] = round_trips([Fill(at(0) + timedelta(seconds=20), "XYZ", REG, 100, 10.0)])
    check("no bar closed yet", entry_rvol(early, bars, curve), None)


def test_each_exit_order_on_its_own() -> None:
    [t] = round_trips([
        Fill(at(1), "EWZ", REG, 179, 32.56, 1.0, order_id=1),
        Fill(at(20), "EWZ", REG, -20, 33.00, 0.5, order_id=2),   # one order,
        Fill(at(20), "EWZ", REG, -15, 33.00, 0.5, order_id=2),   # two fills
        Fill(at(90), "EWZ", REG, -36, 33.57, 1.0, order_id=3),
    ])
    check("two exit orders", [(e.shares, e.price) for e in t.exits], [(35, 33.0), (36, 33.57)])
    t.stop = 32.24
    e = t.exits[0]
    # 35 x 0.44 = 15.40, less its own $1 and 35/179 of the entry's $1
    check("an exit's own P&L", round(t.exit_pnl(e), 2), round(35 * 0.44 - 1.0 - 35 / 179, 2))
    check("and R", round(t.exit_r(e), 2), round(t.exit_pnl(e) / (0.32 * 35), 2))
    check("still open", (t.is_open, t.shares - t.exited), (True, 108))


def test_limit_and_adr1_at_entry() -> None:
    from astor.core.trade_log import entry_range_pct
    from astor.core.types import BarEvent

    [t] = round_trips([Fill(at(5) + timedelta(seconds=10), "XYZ", REG, 100, 10.0)])
    attach_stops([t], [{"time": at(4), "symbol": "XYZ", "account": REG, "stop": 9.5,
                        "limit": 10.05, "source": "enter"}])
    check("limit from the entry", (t.stop, t.limit), (9.5, 10.05))
    bars = [BarEvent("XYZ", at(i), at(i + 1), 10, 10.2 + i * 0.1, 9.8, 10, 1e3) for i in range(8)]
    # bars 09:30-09:34 closed by the entry: high 10.6, low 9.8 -> 0.8 on 10.0
    check("ADR(1) at entry", round(entry_range_pct(t, bars), 2), 8.0)


def test_each_entry_its_own_lot_exits_oldest_first() -> None:
    """KDK 2026-10-29: in, stopped out on half, added, then all out."""
    [t] = round_trips([
        Fill(at(33), "KDK", REG, 1333, 1.358, 2.0, order_id=1),
        Fill(at(72), "KDK", REG, -666, 1.345, 1.0, order_id=2),
        Fill(at(79), "KDK", REG, 923, 1.378, 1.0, order_id=3),
        Fill(at(160), "KDK", REG, -1590, 1.322, 2.0, order_id=4),
    ])
    first, add = t.lots
    check("two entries", [(lot.shares, lot.price) for lot in t.lots], [(1333, 1.358), (923, 1.378)])
    check("the stop-out comes off the first", [e.shares for e in first.exits], [666, 667])
    check("the final sale takes the rest of it, then the add", [e.shares for e in add.exits], [923])
    attach_stops([t], [
        {"time": at(32), "symbol": "KDK", "account": REG, "stop": 1.30, "limit": 1.36, "source": "enter"},
        {"time": at(78), "symbol": "KDK", "account": REG, "stop": 1.33, "limit": 1.38, "source": "enter"},
    ])
    check("each entry its own stop and limit", [(lot.stop, lot.limit) for lot in t.lots], [(1.30, 1.36), (1.33, 1.38)])
    by_lot = sum(lot.pnl(e, t.direction) for lot in t.lots for e in lot.exits)
    check("lots add up to the trade", round(by_lot, 6), round(t.pnl, 6))


def test_current_stop_and_target_for_what_is_held() -> None:
    """For the regular account, out of sight in IBKR Desktop: the stop and
    profit taker working now, beside the stop the entry was sent with."""
    import re
    from types import SimpleNamespace as NS

    from astor.drivers.trades_report import attach_working, format_trades

    def order(sym, acct, action, kind, price, tif="GTC", oid=0, parent=0):
        return NS(contract=NS(symbol=sym), orderStatus=NS(status="Submitted"),
                  order=NS(account=acct, action=action, orderType=kind, tif=tif, orderId=oid,
                           parentId=parent, auxPrice=price if kind == "STP" else 0.0,
                           lmtPrice=price if kind == "LMT" else 0.0))

    trades = round_trips([
        Fill(at(1), "QNT", REG, 9, 50.80), Fill(at(20), "QNT", REG, -3, 52.00),
        Fill(at(5), "ARQQ", REG, 10, 22.00), Fill(at(9), "ARQQ", REG, -10, 22.50),
    ])
    attach_stops(trades, [{"time": at(0), "symbol": "QNT", "account": REG, "stop": 49.93, "source": "enter"}])
    attach_working(trades, [
        order("QNT", REG, "SELL", "STP", 50.80), order("QNT", REG, "SELL", "LMT", 53.19),
        order("QNT", "U1234566", "SELL", "STP", 40.0),            # the other account
        order("ARQQ", REG, "SELL", "LMT", 23.0, tif="DAY"),       # not a target
        order("QNT", REG, "BUY", "LMT", 49.0, oid=7),             # a pending entry...
        order("QNT", REG, "SELL", "STP", 48.0, parent=7),         # ...and its stop
    ])
    qnt, arqq = (t for t in sorted(trades, key=lambda t: t.symbol, reverse=True))
    check("QNT now", (qnt.stops_now, qnt.targets_now), ([50.80], [53.19]))
    check("ARQQ closed: nothing", (arqq.stops_now, arqq.targets_now), ([], []))
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in format_trades([qnt])]
    check("header", "INIT STP LIMIT CUR STP TARGET P&L R" in lines[0], True)
    check("the exit line: no current orders", lines[1].endswith("52 49.93 -- +3.60 +1.38"), True)
    check("the open line: both", lines[2], "open 6 -- 49.93 -- 50.80 53.19 -- --")


def test_a_carried_entry_from_astors_own_records() -> None:
    """GDX, 2026-12-11: bought overnight, sold the next morning; IBKR's
    executions start at today, so only astor's own record has the entry."""
    import tempfile
    from datetime import date
    from pathlib import Path

    from astor.core.store import TriggerStore
    from astor.core.trade_log import attach_carried
    from astor.drivers.trades_report import format_trades

    night = datetime(2026, 12, 10, 21, 5, tzinfo=ET)
    store = TriggerStore(Path(tempfile.mkdtemp()) / "t.db")
    store.start_run("r", "live", {})
    for when, kind, price, x in [
        (night - timedelta(minutes=1), "order_enter", 0.0, {"stop": 76.5, "limit": 78.3}),
        (night, "order_fill", 78.10, {"qty": 50.0}),
        (night, "order_fill", 99.0, {"qty": 5.0, "dry_run": True}),   # not real
        (OPEN, "order_fill", 79.0, {"qty": 10.0}),                    # today's: in IBKR's fills
    ]:
        store.record_alert("r", kind, "GDX", "long", when, price, when,
                           {"account": REG, "ok": True, "dry_run": False} | x)
    store.commit()
    records = store.earlier_entries(date(2026, 12, 1), datetime(2026, 12, 10, 20, 0, tzinfo=ET) + timedelta(hours=1, minutes=30))
    check("the night's entry and fill only", [(r["kind"], r.get("price")) for r in records],
          [("enter", None), ("fill", 78.10)])

    def gdx(start=50):
        [t] = round_trips([Fill(at(23), "GDX", REG, -50, 78.485, 1.0)], start={("GDX", REG): start})
        return t

    t = gdx()
    attach_carried([t], records, {})
    lot = t.lots[0]
    check("time, price and stop", (lot.time, lot.price, lot.stop, lot.limit), (night, 78.10, 76.5, 78.3))
    check("so P&L and R", (round(lot.pnl(lot.exits[0], "long"), 2), round(lot.r(lot.exits[0], "long"), 2)),
          (18.25, 0.23))
    row = [ln for ln in format_trades([t]) if "GDX" in ln][0]
    check("IN with the date", "12-10 21:05" in row and "78.1 " in row, True)

    t = gdx(start=60)
    attach_carried([t], records, {})
    check("10 shares unaccounted for: unknown", t.lots[0].price, None)
    t = gdx()
    attach_carried([t], records, {("GDX", REG): 81.0})
    check("IBKR's average cost disagrees: unknown", t.lots[0].price, None)
    t = gdx()
    attach_carried([t], records, {("GDX", REG): 78.12})
    check("agrees, commission in it", t.lots[0].price, 78.10)


def test_trades_reports_the_closed_day_until_4am() -> None:
    """`trades sheet` at 20:00 PT, 2026-12-28: 'No trades today' -- IBKR's
    day had rolled at 20:00 ET. The report's rolls at 4:00 ET."""
    from datetime import date

    from astor.core.trade_log import report_day

    mon, tue = date(2026, 12, 28), date(2026, 12, 29)
    check("the session", report_day(datetime(2026, 12, 28, 10, 24, tzinfo=ET)), mon)
    check("past IBKR's roll: still the day", report_day(datetime(2026, 12, 28, 20, 0, tzinfo=ET)), mon)
    check("midnight PT", report_day(datetime(2026, 12, 29, 3, 0, tzinfo=ET)), mon)
    check("3:59", report_day(datetime(2026, 12, 29, 3, 59, tzinfo=ET)), mon)
    check("4:00: the next", report_day(datetime(2026, 12, 29, 4, 0, tzinfo=ET)), tue)
    check("Friday night: Friday's", report_day(datetime(2027, 1, 1, 23, 0, tzinfo=ET)), date(2027, 1, 1))


def test_the_trading_day_rolls_at_8pm() -> None:
    """IBKR's 23x5 day: 20:00 the evening before to 20:00. PL, 2026-12-11:
    bought 16:54, after a restart made live's session Monday's."""
    import tempfile
    from datetime import date
    from pathlib import Path

    from astor.core.store import TriggerStore
    from astor.core.trade_log import trading_day, trading_day_window

    fri = date(2026, 12, 11)
    check("after hours: the same day", trading_day(datetime(2026, 12, 11, 16, 54, tzinfo=ET)), fri)
    check("19:59 still", trading_day(datetime(2026, 12, 11, 19, 59, tzinfo=ET)), fri)
    check("Friday night: Monday's", trading_day(datetime(2026, 12, 11, 21, 30, tzinfo=ET)), date(2026, 12, 14))
    check("Sunday evening: Monday's", trading_day(datetime(2026, 12, 13, 18, 30, tzinfo=ET)), date(2026, 12, 14))
    check("Thursday night: Friday's", trading_day(datetime(2026, 12, 10, 21, 5, tzinfo=ET)), fri)
    check("Monday from Friday 20:00", trading_day_window(date(2026, 12, 14), ET),
          (datetime(2026, 12, 11, 20, 0, tzinfo=ET), datetime(2026, 12, 14, 20, 0, tzinfo=ET)))

    store = TriggerStore(Path(tempfile.mkdtemp()) / "t.db")
    store.start_run("r", "live", {})
    for when, stop in [(datetime(2026, 12, 10, 21, 4, tzinfo=ET), 76.5),   # Thursday night: Friday's
                       (datetime(2026, 12, 11, 16, 54, tzinfo=ET), 11.49),  # after hours
                       (datetime(2026, 12, 11, 21, 0, tzinfo=ET), 9.0)]:    # Monday's
        store.record_alert("r", "order_enter", "XYZ", "long", when, 0.0, when,
                           {"account": REG, "ok": True, "stop": stop})
    store.commit()
    check("Friday's stops", [r["stop"] for r in store.stop_records(*trading_day_window(fri, ET))], [76.5, 11.49])


def test_sheet_rows() -> None:
    """MRNA 2026-12-17's shape: one entry, three exits, a moved stop -- a
    row per exit, newest first, with the sheet's own formulas."""
    import tempfile
    from pathlib import Path

    from astor.core.store import TriggerStore
    from astor.drivers.trades_report import SHEET_COLUMNS, sheet_rows

    trades = round_trips([
        Fill(at(16), "MRNA", REG, 7, 253.12, 1.0, order_id=1),
        Fill(at(48), "MRNA", REG, -2, 268.39, 1.0, order_id=2),
        Fill(at(78), "MRNA", REG, -2, 281.485, 1.0, order_id=3),
        Fill(at(89), "MRNA", REG, -3, 273.67, 1.0, order_id=4),
        Fill(at(95), "XYZ", REG, -10, 50.0, 1.0, order_id=5),   # still open: left out
    ])
    attach_stops(trades, [{"time": at(15), "symbol": "MRNA", "account": REG, "stop": 241.57,
                           "limit": None, "source": "enter"}])
    trades[0].lots[0].rvol, trades[0].lots[0].adr1_pct = 5.37, 8.3

    store = TriggerStore(Path(tempfile.mkdtemp()) / "t.db")
    store.start_run("r", "live", {})
    for when, kind, x in [
        (at(60), "order_stop", {"after": "7@255.00"}),
        (at(70), "trail_breakeven", {"breakeven": 260.0}),
        (at(75), "order_stop", {"after": "3@262.00, 4@258.00"}),   # split
        (at(76), "order_stop", {"after": "7@299.00", "dry_run": True}),   # not real
        (at(77), "order_stop", {"after": "7@299.00", "ok": False}),       # refused
    ]:
        store.record_alert("r", kind, "MRNA", "long", when, 0.0, when,
                           {"account": REG, "ok": True, "dry_run": False} | x)
    store.commit()
    moves = store.stop_moves(at(0), at(400))
    check("real moves only", [m["stops"] for m in moves], [[255.0], [260.0], [262.0, 258.0]])

    rows, still_open = sheet_rows(trades, moves)
    check("a row per exit; the open one left out", (len(rows), still_open), (3, 1))
    cells = [r.split("\t") for r in rows]
    check("28 columns, A..AB", {len(c) for c in cells}, {len(SHEET_COLUMNS)})
    col = {name: i for i, name in enumerate("A B C D E F G H I J K L M N O P Q R S T U V W X Y Z AA AB".split())}
    check("newest exit first", [c[col["N"]] for c in cells], ["273.67", "281.485", "268.39"])
    check("name, acct, rv20", cells[0][:4], ["MRNA", "reg", "", "5.37"])
    check("the entry in Pacific time", cells[0][col["I"]], "10/19/26 6:46")
    check("the exit too", cells[0][col["V"]], "10/19/26 7:59")
    check("risk from the original stop", cells[0][col["H"]], f"{11.55 / 253.12:.4%}")
    check("the stop each exit saw: original, moved, split's farthest",
          [c[col["O"]] for c in cells][::-1], ["241.57", "258", "258"])
    check("the formulas on their own rows", (cells[0][col["G"]], cells[2][col["G"]]), ("=P2/H2", "=P4/H4"))
    check("Max l on row 3", cells[1][col["X"]], "=(O3-M3)*L3*J3*AB3-MAX(if($AB3=1,2,6), 2*L3*0.005)")
    check("yours blank, fx 1", (cells[0][col["E"]], cells[0][col["Z"]], cells[0][col["AB"]]), ("", "", "1"))


def _plain(lines):
    import re

    return [re.sub(r"\x1b\[[0-9;]*m", "", x) for x in lines]


def _day_trades():
    """10:00 KRMN long, stopped at -1R; 10:20 XE long, half out at +1R,
    half still held; 10:40 ANT short, out at +2R; 10:50 BE long, no stop
    astor knows of; and a carried CSIQ long from an earlier day."""
    from astor.core.trade_log import Lot, Trade

    trades = round_trips([
        Fill(at(30), "KRMN", REG, 100, 41.0), Fill(at(40), "KRMN", REG, -100, 40.0),
        Fill(at(50), "XE", REG, 200, 10.0), Fill(at(60), "XE", REG, -100, 10.5),
        Fill(at(70), "ANT", REG, -100, 20.0), Fill(at(75), "ANT", REG, 100, 19.0),
        Fill(at(80), "BE", REG, 50, 50.0),
    ])
    attach_stops(trades, [
        {"time": at(29), "symbol": "KRMN", "account": REG, "stop": 40.0, "source": "enter"},
        {"time": at(49), "symbol": "XE", "account": REG, "stop": 9.5, "source": "enter"},
        {"time": at(69), "symbol": "ANT", "account": REG, "stop": 20.5, "source": "enter"},
    ])
    carried = Trade("CSIQ", REG, "long", carried=100)
    carried.lots = [Lot(at(-3 * 1440), 100, 9.0, remaining=100, stop=8.0)]
    return trades + [carried]


def test_day_rs_counts_exits_and_whats_held() -> None:
    from astor.core.day_warnings import day_rs

    rs, skipped = day_rs(_day_trades(), OPEN.date(), {"XE": 9.6, "BE": 49.0, "CSIQ": 5.0})
    check("each of today's entries in R", [(x.symbol, round(x.r, 2), x.open) for x in rs],
          [("KRMN", -1.0, False), ("XE", 0.1, True), ("ANT", 2.0, False)])
    check("no stop: left out, said", skipped, ["BE long at 10:50: no stop known, not counted"])
    rs, skipped = day_rs(_day_trades(), OPEN.date(), {"XE": 9.0})
    check("XE now under its stop: half out at +1R, half -2R", round(rs[1].r, 2), -0.5)
    check("no price for what's held: said", day_rs(_day_trades(), OPEN.date(), {})[1][0],
          "XE long at 10:20: no price now, not counted")


def test_day_rs_falls_back_to_the_working_stop() -> None:
    from astor.core.day_warnings import day_rs

    trades = _day_trades()
    be = next(t for t in trades if t.symbol == "BE")
    be.stops_now = [48.0, 49.0]  # split: the farther is what's at risk
    rs, skipped = day_rs(trades, OPEN.date(), {"XE": 9.6, "BE": 51.0})
    check("BE: +1 on 2 of risk", [round(x.r, 2) for x in rs if x.symbol == "BE"], [0.5])
    check("nothing left out", skipped, [])


def test_day_warnings() -> None:
    from astor.core.day_warnings import day_rs, warnings

    rs, skipped = day_rs(_day_trades(), OPEN.date(), {"XE": 9.6, "BE": 49.0})
    morning = at(120)
    check("long: -0.90R; KRMN lost", _plain(warnings(rs, skipped, "KRMN", "long", morning)), [
        "✗ long is negative today: −0.90R -- KRMN −1.00R, XE +0.10R open",
        "✗ KRMN already lost long today: −1.00R from 10:00",
        "- BE long at 10:50: no stop known, not counted",
    ])
    check("another long: the direction only", len(warnings(rs, skipped, "NVDA", "long", morning)), 2)
    check("short: up today, nothing", warnings(rs, skipped, "ANT", "short", morning), [])
    afternoon = OPEN.replace(hour=15, minute=0)
    check("from 12:00 PT: the ticker's only", _plain(warnings(rs, skipped, "KRMN", "long", afternoon))[:1],
          ["✗ KRMN already lost long today: −1.00R from 10:00"])
    rs, skipped = day_rs(_day_trades(), OPEN.date(), {"XE": 9.0, "BE": 49.0})
    check("adding to a loser that's still open", _plain(warnings(rs, [], "XE", "long", morning))[1],
          "✗ XE already lost long today: −0.50R open from 10:20")


def test_early_entry_warning_in_bold() -> None:
    """Before 9:55 ET a bold line leads, with or without a losing day."""
    from astor.core.day_warnings import warnings

    early = warnings([], [], "NVDA", "long", OPEN.replace(minute=40))
    check("09:40: one bold line", (len(early), early[0].startswith("\033[1m"),
                                   "09:40 ET, before 9:55 (6:55 PT)" in early[0]), (1, True, True))
    check("09:55: none", warnings([], [], "NVDA", "long", OPEN.replace(minute=55)), [])
    check("pre-market: none", warnings([], [], "NVDA", "long", OPEN.replace(hour=8)), [])

def test_reentry_signal_under_warning_2() -> None:
    """KRMN out at 40.00: the signal is a close over 40.00 + 0.25 x the
    day's range; 5%+ the trade's way on the day is flagged -- re-entries
    that far along lost (2026-12-22)."""
    from astor.core.day_warnings import day_rs, warnings

    rs, skipped = day_rs(_day_trades(), OPEN.date(), {"XE": 9.6, "BE": 49.0})
    check("the last exit kept", [(x.symbol, x.exit) for x in rs], [("KRMN", 40.0), ("XE", 10.5), ("ANT", 19.0)])
    lines = _plain(warnings(rs, [], "KRMN", "long", at(120), price=40.3, day_range=2.0, prev_close=39.0))
    check("under warning 2: not yet", lines[2],
          "  re-entry signal: a close over 40.50 (exit 40.00 + 0.25x today's range 2.00) -- not yet, now 40.30")
    check("and the day so far", lines[3], "  +3.3% long's way on the day")
    lines = _plain(warnings(rs, [], "KRMN", "long", at(120), price=41.2, day_range=2.0, prev_close=39.0))
    check("reached, and 5.6% along: flagged",
          (lines[2].endswith("reached, now 41.20"), lines[3]),
          (True, "  ✗ +5.6% long's way on the day: re-entries 5%+ that way lost"))
    check("no range before the open: no signal line",
          len(warnings(rs, [], "KRMN", "long", at(120), price=40.3, prev_close=39.0)), 3)
    rs, _ = day_rs(_day_trades(), OPEN.date(), {"XE": 9.0, "BE": 49.0})
    check("a loser still open is an add: no signal", len(warnings(rs, [], "XE", "long", at(120), 9.0, 2.0, 9.5)), 2)


def test_exit_watch_alerts_once_near_the_signal() -> None:
    from astor.core.day_warnings import ExitWatch

    w = ExitWatch("MP", "long", 40.0, at(30))
    check("0.15x: not yet", w.on_close(40.3, at(60), 2.0, 39.0), None)
    text = _plain([w.on_close(40.4, at(61), 2.0, 39.0)])[0]
    check("0.2x: says where the signal is",
          text, "close 40.40 is 0.20x today's range over your exit 40.00 -- the re-entry signal is a close over 40.50 (0.25x); +3.6% long's way on the day")
    check("once", w.on_close(40.6, at(62), 2.0, 39.0), None)
    short = ExitWatch("ANT", "short", 20.0, at(30))
    check("a short: under the exit", "under your exit 20.00" in short.on_close(19.5, at(60), 2.0, 21.0), True)
    late = ExitWatch("MP", "long", 40.0, at(30))
    check("after 15:00: none", late.on_close(41.0, OPEN.replace(hour=15, minute=1), 2.0, 39.0), None)
    check("no range: none", late.on_close(41.0, at(60), None, 39.0), None)


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main() -> None:
    for fn in TESTS:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(TESTS)} tests passed.")


if __name__ == "__main__":
    main()
