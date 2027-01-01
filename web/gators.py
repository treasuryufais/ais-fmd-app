"""
The Gators' games for the plan's calendar: football, men's basketball and baseball, each switched on or off.

Dates and times come from the public calendar floridagators.com publishes, so a kickoff shows here once it is
announced (asked for by Mason, 2026-12-31). Nothing is sent with the request. What it can't give still comes from
what the site keeps itself: the football schedule the treasurer saved, and the basketball list in
`ais_fmd/config/basketball_games.json`, which also has the ranks. If the calendar can't be reached those two are used
alone, and the page says so.

The sample site and the tests never go to the internet: they read a saved copy beside the sample database, if there is one.
"""

from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import boot
import pandas as pd
from ais_fmd import settings
from ais_fmd.domain import game_schedule

CAMPUS = ZoneInfo("America/New_York")
ADDRESS = "https://floridagators.com/calendar.ashx/calendar.ics"
SAVED = boot.WEB / ".sandbox" / "gators.ics"
KEEP, RETRY, WAIT, MOST_BYTES = 3 * 3600, 600, 4.0, 3_000_000

SPORTS = {"football": "Football", "basketball": "Basketball", "baseball": "Baseball"}
SWITCHES = (("fh", "Football home"), ("fa", "Football away"), ("mb", "Men's basketball"), ("bb", "Baseball"))
USUAL = ("fh", "fa", "mb")
REF = r"game:(?:(?:football|baseball):)?\d{4}-\d{2}-\d{2}"


@dataclass(frozen=True)
class Game:
    sport: str
    day: date | None            # None: not announced
    opponent: str
    venue: str                  # "home", "away" or "neutral"
    time: str | None = None     # "19:00" on campus, once announced
    place: str = ""
    rank: int | None = None
    tv: str = ""

    @property
    def ref(self) -> str:
        """What the plan's editor is opened with. Basketball keeps the address it had before there were other sports."""
        head = "" if self.sport == "basketball" else f"{self.sport}:"
        return f"game:{head}{self.day.isoformat()}" if self.day else ""

    @property
    def switch(self) -> str:
        return {"basketball": "mb", "baseball": "bb"}.get(self.sport) or ("fh" if self.venue == "home" else "fa")

    @property
    def title(self) -> str:
        return f"{SPORTS[self.sport]} {'at' if self.venue == 'away' else 'vs'} {self.opponent}"


def picked(raw: object) -> tuple[str, ...]:
    """The switches named in an address or kept from before; the usual ones when there is nothing to go by."""
    if raw is None:
        return USUAL
    asked = set(str(raw).split(","))
    return tuple(key for key, _ in SWITCHES if key in asked)


# --- The published calendar -----------------------------------------------------------------


_ABOUT = re.compile(r"^(?:\[[A-Z]\]\s*)?Florida Gators (Football|Men's Basketball|Baseball) (vs\.?|at) (.+)$")


def _said(line: str) -> str:
    return html.unescape(re.sub(r"\\([,;\\])", r"\1", line)).strip()


def parse(text: str) -> list[Game]:
    """The three sports' games. An entry with no place yet (a tournament they may not reach) is left out."""
    out: dict[tuple, Game] = {}
    for entry in re.sub(r"\r?\n[ \t]", "", text).split("BEGIN:VEVENT")[1:]:
        fields = {}
        for line in entry.splitlines():
            name, colon, value = line.partition(":")
            if colon:
                fields.setdefault(name.split(";")[0].upper(), value.strip())
        about, starts = _ABOUT.match(_said(fields.get("SUMMARY", ""))), fields.get("DTSTART", "")
        place = _said(fields.get("LOCATION", ""))
        if not about or not place:
            continue
        try:
            if re.fullmatch(r"\d{8}", starts):
                day, at = datetime.strptime(starts, "%Y%m%d").date(), None
            else:
                when = datetime.strptime(starts, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone(CAMPUS)
                day, at = when.date(), f"{when:%H:%M}"
        except ValueError:
            continue
        sport = {"Football": "football", "Baseball": "baseball"}.get(about[1], "basketball")
        home = place.startswith("Gainesville")
        tv = re.search(r"(?:^|\\n)TV: (.+?)(?:\\n|$)", fields.get("DESCRIPTION", ""))
        game = Game(sport, day, " ".join(about[3].split())[:60], "home" if home else "away" if about[2] == "at" else "neutral", at,
                    place.split(", ", 2)[-1] if home else "", tv=_said(tv[1])[:40] if tv else "")
        out.setdefault((sport, day), game)      # a doubleheader is one line on its day
    return sorted(out.values(), key=lambda g: (g.day, g.sport))


_kept: tuple[float, list[Game] | None] = (0.0, None)


def forget() -> None:
    global _kept
    _kept = (0.0, None)


def _fetch() -> str:
    import httpx

    with httpx.stream("GET", ADDRESS, timeout=WAIT, follow_redirects=True, headers={"User-Agent": "calendar-reader/1.0"}) as answer:
        answer.raise_for_status()
        body = b""
        for part in answer.iter_bytes():
            body += part
            if len(body) > MOST_BYTES:
                raise ValueError("more than a calendar")
    return body.decode("utf-8", errors="replace")


def published() -> list[Game] | None:
    """The published games, read again every few hours. None when there is no reading them; the last good ones are kept."""
    global _kept
    if settings.is_sandbox():
        return parse(SAVED.read_text(encoding="utf-8")) if SAVED.exists() else None
    until, games = _kept
    if time.monotonic() < until:
        return games
    try:
        games, lasts = parse(_fetch()) or games, KEEP
    except Exception:  # noqa: BLE001 - the plan must open without it
        lasts = RETRY
    _kept = (time.monotonic() + lasts, games)
    return games


# --- A semester's games ---------------------------------------------------------------------


@dataclass(frozen=True)
class Schedule:
    games: tuple[Game, ...] = ()
    live: bool = False              # the published calendar was read
    football_saved: bool = False    # football is the list the treasurer keeps

    def of(self, sport: str) -> list[Game]:
        return [g for g in self.games if g.sport == sport]

    def shown(self, on: tuple[str, ...]) -> list[Game]:
        return [g for g in self.games if g.day and g.switch in on]

    def find(self, ref: str) -> Game | None:
        return next((g for g in self.games if g.day and g.ref == ref), None)


def _saved_football(frame: pd.DataFrame | None) -> list[Game]:
    out = []
    for row in ([] if frame is None or frame.empty else frame.to_dict("records")):
        if str(row.get("sport") or "football") != "football" or not str(row.get("opponent") or "").strip():
            continue
        when, venue = pd.to_datetime(row.get("game_date"), errors="coerce"), str(row.get("venue") or "home")
        out.append(Game("football", when.date() if pd.notna(when) else None, str(row["opponent"]).strip(),
                        venue if venue in game_schedule.VENUES else "home"))
    return out


def _joined(saved: list[Game], live: list[Game]) -> list[Game]:
    """
    The treasurer's list with the published one filling it in: each saved game takes its time from the published game on
    that day, or its day too when it was saved without one, and published games nobody typed in are added.
    """
    left, out = list(live), []
    for game in saved:
        match = next((g for g in left if (g.day == game.day if game.day else g.opponent.lower() == game.opponent.lower())), None)
        if match:
            left.remove(match)
            game = replace(game, day=match.day, time=match.time, place=match.place, tv=match.tv)
        out.append(game)
    # Saved on a day the game has since moved from: the same opponent in the same place is the same game.
    moved = {(g.opponent.lower(), g.venue) for g in saved}
    return out + [g for g in left if (g.opponent.lower(), g.venue) not in moved]


def schedule(window: tuple[date, date], semester: str, saved: pd.DataFrame | None) -> Schedule:
    low, high = window
    found = published()
    live = [g for g in found or [] if low <= g.day <= high]
    listed = [Game("basketball", g["date"], g["opponent"], "home", g["time"], "O'Connell Center", g["rank"], g["tv"] or "")
              for g in game_schedule.basketball_home_games(low, high)]

    # The published calendar drops games a month after they are played, so the site's own list stands for those days.
    begins = min((g.day for g in found or []), default=date.max)
    known = {(g.day, g.opponent.lower()): g for g in listed}
    hoops = [g for g in listed if g.day < begins]
    for game in (g for g in live if g.sport == "basketball"):
        own = known.get((game.day, game.opponent.lower()))
        hoops.append(replace(game, rank=own.rank, tv=game.tv or own.tv, time=game.time or own.time) if own else game)

    saved_games = _saved_football(saved) if game_schedule.is_football_semester(semester) else []
    football = _joined(saved_games, [g for g in live if g.sport == "football"])
    kept = bool(saved_games)
    games = [*football, *hoops, *(g for g in live if g.sport == "baseball")]
    return Schedule(tuple(sorted(games, key=lambda g: (g.day is None, g.day or date.max, g.sport, g.opponent))), found is not None, kept)
