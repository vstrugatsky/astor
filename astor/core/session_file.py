"""tickers.txt: everything `live` needs to know before the session, one
file to edit the night before. A keyword starts each line:

    sleep 7.5                    last night's sleep score, 4 to 10
    watch TSAT, XE, ASTS         tickers to watch
    long AGLT, ONDS              tickers with a long bias
    short PRGS, ANT              ... a short bias
    alert NVDA > 150             a price alert, as typed after `alert`
    alert META s, < 640          several at once, ', ' between

Any line may repeat but sleep. '#' starts a comment. A line that can't be
read is reported and skipped, not fatal: the session should start anyway.
A missing sleep score is reported too; the checklist then judges without it.

Replaced alerts.txt, 2026-12-21.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from astor.core.order_entry import CommandError
from astor.core.price_alerts import AlertSpec, parse_alert, parse_alerts

SLEEP_MIN, SLEEP_MAX = 4.0, 10.0
KEYWORDS = ("sleep", "watch", "long", "short", "alert")
_SLEEP = re.compile(r"^\d{1,2}(\.\d)?$")
_SYM = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")


@dataclass
class TickersFile:
    sleep: float | None = None
    watch: list[str] = field(default_factory=list)
    # The biases and price alerts, in file order
    alerts: list[AlertSpec] = field(default_factory=list)

    @property
    def symbols(self) -> list[str]:
        """Everything watched: the watch list, then the biased and alerted."""
        return list(dict.fromkeys(self.watch + [a.symbol for a in self.alerts]))


def uses_keywords(text: str) -> bool:
    """A file in this format, not a plain list of symbols -- universe.txt
    and old watchlists still read as one."""
    return any(_keyword(line) in KEYWORDS for line in text.splitlines())


def _keyword(line: str) -> str:
    words = line.split("#", 1)[0].split()
    return words[0].lower() if words else ""


def _symbols(rest: str) -> list[str]:
    syms = [s.upper() for s in rest.replace(",", " ").split()]
    if not syms:
        raise CommandError("needs a comma-separated list of tickers")
    bad = [s for s in syms if not _SYM.match(s)]
    if bad:
        raise CommandError(f"{', '.join(bad)} {'isn' if len(bad) == 1 else 'aren'}'t a ticker")
    return [s.replace(".", " ") for s in syms]


def parse_sleep(rest: str) -> float:
    word = rest.strip()
    if not _SLEEP.match(word):
        raise CommandError(f"sleep '{word}' isn't a number with at most one decimal (7, 6.5)")
    v = float(word)
    if not SLEEP_MIN <= v <= SLEEP_MAX:
        raise CommandError(f"sleep {word} isn't from {SLEEP_MIN:g} to {SLEEP_MAX:g}")
    return v


def set_sleep(text: str, sleep: float) -> str:
    """The file with its sleep line set to `sleep`: rewritten in place, or
    added first when there is none. Everything else as it was."""
    out, found = [], False
    for line in text.splitlines():
        if _keyword(line) == "sleep" and not found:
            found = True
            _, hash_, comment = line.partition("#")
            line = f"sleep {sleep:g}" + (f"  #{comment}" if hash_ else "")
        out.append(line)
    if not found:
        out.insert(0, f"sleep {sleep:g}")
    return "\n".join(out) + "\n"


def parse_tickers_file(text: str) -> tuple[TickersFile, list[str]]:
    """The file's contents, and a line for each problem."""
    out, errors = TickersFile(), []
    sleep_line = False  # one given, readable or not
    biased: dict[str, tuple[str, int]] = {}  # symbol: (long|short, line)
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        word, _, rest = line.partition(" ")
        word = word.lower()
        try:
            if word == "sleep":
                sleep_line = True
                if out.sleep is not None:
                    raise CommandError("sleep given twice")
                out.sleep = parse_sleep(rest)
            elif word == "watch":
                out.watch += _symbols(rest)
            elif word in ("long", "short"):
                for sym in _symbols(rest):
                    if sym in biased and biased[sym][0] != word:
                        raise CommandError(f"{sym} is already {biased[sym][0]} (line {biased[sym][1]})")
                    if sym not in biased:
                        biased[sym] = (word, n)
                        out.alerts.append(parse_alert(f"{sym} {word}"))
            elif word == "alert":
                out.alerts += parse_alerts(rest)
            else:
                raise CommandError(f"starts with '{word}', not one of {', '.join(KEYWORDS)}")
        except CommandError as e:
            errors.append(f"line {n} '{line}': {e}")
    if not sleep_line:
        errors.append(
            f"no sleep score -- 'sleep N' ({SLEEP_MIN:g} to {SLEEP_MAX:g}) in the file or the console; "
            "the checklist judges without it until then"
        )
    return out, errors
