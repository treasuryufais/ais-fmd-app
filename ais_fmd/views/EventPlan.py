"""
Plan -- a VP plans next semester's events from what the committee did before
(2026-11-27).

Planning a semester used to start from a blank calendar and a list of past
event kinds. This page does the first pass for the VP: from every event the
committee has held and the purchases linked to them, `domain/event_recommender`
works out what usually happens when, how many people come and what each kind
costs.

The calendar opens on the plan itself. "Show suggestions" lays the suggestions
over it as dashed ghosts; the + on one opens it filled in, ready to change, and
adding it closes the dashed ring into a solid one. An event already on the club
calendar opens too, so a cost can be put against it: that makes a row in the
plan tied to the club event (`suggestion_key` "club:<id>"), and the two show as
one. The club's own Google Calendar is never changed from here.

Cost is one rough figure (with what this kind of event cost before, one tap
away) or a list of things to buy, added up (`domain/plan_costs`).

The top answers one question: of this budget, how much is spent, how much is
promised to events still to come, and how much is left.

The planner (figures, calendar, suggestions) is one `st.fragment`, so a drag, a
pick or a skip redraws only that part. Saves are shown at once and written in
the background (data/outbox.py). "Undo last change" takes back the last move,
add, skip or delete, which is why none of them asks "are you sure".

Who plans what: a VP plans only their own committee (identity.committee_id),
and the money behind the suggestions is their own committee's transactions
only. The treasurer picks any VP committee; the president can look but not
change anything (`identity.read_only`; the repositories refuse them too).

Saving goes through `repositories.save_planned_event`, which changes only the
fields sent, so a drag sends just the new date.
"""

from __future__ import annotations

import dataclasses
import hashlib
import importlib
import inspect
import re
import types
from datetime import date, time
from html import escape

import pandas as pd
import streamlit as st
from streamlit.errors import StreamlitAPIException

from ais_fmd import auth
from ais_fmd.config import vp_committees
from ais_fmd.config.categories import committee_name
from ais_fmd.data import outbox
from ais_fmd.data import repositories as repo
from ais_fmd.domain import budgets as budget_domain
from ais_fmd.domain import committee_plan as plan
from ais_fmd.domain import event_ideas
from ais_fmd.domain import game_schedule
from ais_fmd.domain import event_recommender as recommender
from ais_fmd.domain import plan_costs, vp_metrics
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import date_range_for_semester, ordered_semesters
from ais_fmd.ui import committee_charts, plan_calendar as cal, shell, theme

identity = auth.require(auth.Role.OFFICER)
scoped = identity.committee_scoped
can_edit = identity.can_write or (scoped and not identity.read_only)
TODAY = date.today()


OPEN_KEY = "event_plan_open"      # (mode, ref) to open on this run; tests set it directly
INJECT_KEY = "event_plan_inject"  # a calendar trigger ('{"type": ...}|stamp'); tests set it directly
UNDO_KEY = "event_plan_undo"      # one slot: what "Undo last change" would do
ANNOUNCE_KEY = "event_plan_announce"
SHOW_KEY = "event_plan_show_suggestions"   # suggestions drawn on the calendar; off until asked for
VIEW_KEY = "event_plan_view"
EXPLAINED_KEY = "event_plan_explained"
DEFAULT_SHARE = recommender.DEFAULT_BUDGET_SHARE

# --- Which committee ------------------------------------------------------------

if scoped and identity.committee_id is None:
    shell.page_header("Plan", "Plan next semester's events from what your committee did before.")
    shell.empty_state("No committee assigned to your account", " Ask the treasurer to add your email under Officer Access.")
    st.stop()

if scoped:
    committee_id = int(identity.committee_id)
    title = vp_committees.title_for(committee_id)
    shell.page_header("Plan", f"Plan {escape(title)}'s events from what the committee did before.")
else:
    shell.page_header("Plan", "Plan a committee's events from what it did before.")

semesters_known = ordered_semesters(repo.load_bundle().terms)


def _season_year(name: str) -> tuple[int, int]:
    match = re.match(r"^\s*(spring|summer|fall|winter)\s+(\d{4})", name or "", re.I)
    if not match:
        return (9999, 0)
    return int(match.group(2)), {"spring": 1, "summer": 2, "fall": 3, "winter": 0}[match.group(1).lower()]


def _semester_options() -> tuple[list[str], str]:
    """Semesters worth planning: this one, the next few, and any the treasurer set up that haven't ended."""
    season = "Spring" if TODAY.month <= 4 else "Summer" if TODAY.month <= 7 else "Fall"
    this = f"{season} {TODAY.year}"
    following = plan.next_semester_name(this) or this
    # In January the spring in hand is still the one being planned, not next fall.
    first = this if TODAY.month in (1, 5, 8) else following
    names = [this, following]
    for _ in range(2):
        names.append(plan.next_semester_name(names[-1]) or names[-1])
    terms = repo.load_bundle().terms
    for name in semesters_known:
        window = date_range_for_semester(terms, name)
        if window is not None and pd.Timestamp(window[1]).date() >= TODAY:
            names.append(name)
    return sorted(dict.fromkeys(names), key=_season_year), first


semester_options, default_semester = _semester_options()
semester_column, committee_column, _spacer = st.columns([2, 2, 2])
with semester_column:
    semester = st.selectbox("Semester to plan", semester_options, index=semester_options.index(default_semester),
                            key="event_plan_semester")
if not scoped:
    with committee_column:
        choices = {c.title: int(c.budget_ids[0]) for c in vp_committees.VP_COMMITTEES}
        chosen = st.selectbox("Committee", list(choices), index=list(choices).index("Membership")
                              if "Membership" in choices else 0, key="event_plan_committee")
    committee_id = choices[chosen]
    title = chosen

allowed = (int(committee_id),)
line_ids = vp_committees.budget_ids_for(committee_id)
line_names = [committee_name(c) for c in line_ids]

bundle = repo.load_bundle()
known_window = date_range_for_semester(bundle.terms, semester)
window = (pd.Timestamp(known_window[0]).date(), pd.Timestamp(known_window[1]).date()) if known_window is not None \
    else event_ideas.guess_window(semester)
if window is None:
    shell.empty_state("Can't tell the dates of this semester", f"'{semester}' isn't named like 'Spring 2027'.")
    st.stop()

if identity.read_only:
    auth.read_only_notice(identity)

# --- Data: this committee's own history only --------------------------------------

all_events = repo.load_events()
try:
    links = repo.load_event_links()
except Exception:  # noqa: BLE001 - no links table yet: costs are simply unknown
    links = pd.DataFrame(columns=["transaction_id", "event_id", "status", "confidence"])
transactions = bundle.transactions
if transactions is not None and not transactions.empty:
    transactions = transactions[pd.to_numeric(transactions["budget_category"], errors="coerce").isin(line_ids)]
my_events = all_events[all_events["committee_id"].isin(line_ids)] if not all_events.empty else all_events


def _load(loader, *args):
    """Saved rows, or None where this deployment can't store them yet."""
    try:
        return loader(*args)
    except Exception:  # noqa: BLE001 - a missing table is a deployment state, not an error
        return None


def _profiles() -> list:
    """What each kind of event has looked like. Cached per session until the history changes."""
    stamp = (int(committee_id), len(my_events), len(links), len(transactions),
             round(float(pd.to_numeric(transactions["amount"], errors="coerce").sum()), 2) if len(transactions) else 0.0)
    cached = st.session_state.get("_event_plan_profiles")
    if cached and cached[0] == stamp:
        return cached[1]
    found = recommender.build_profiles(my_events, links, transactions, bundle.terms, int(committee_id), today=TODAY)
    st.session_state["_event_plan_profiles"] = (stamp, found)
    return found


def _position(name: str) -> dict:
    """The committee's budget for a semester and what it has already spent of it."""
    try:
        summary = budget_domain.budget_vs_actual(bundle.transactions, bundle.budgets, bundle.terms, name)
        found = vp_metrics.rollup(summary, line_names)
        return {"budget": float(found["budget"] or 0.0), "spent": float(found["spent"] or 0.0)}
    except Exception:  # noqa: BLE001 - a semester with no terms row has no budget
        return {"budget": 0.0, "spent": 0.0}


def _budget_for(name: str) -> float:
    return _position(name)["budget"]


def _fallback_budget(name: str) -> tuple[str, float] | None:
    """The committee's latest budget for the same season, else its latest of any term (earlier than `name`)."""
    year, season = _season_year(name)
    earlier = [n for n in semesters_known if _season_year(n) < (year, season)]
    figures = [(n, _budget_for(n)) for n in sorted(earlier, key=_season_year, reverse=True)]
    figures = [(n, b) for n, b in figures if b > 0]
    same = [f for f in figures if _season_year(f[0])[1] == season]
    return (same or figures or [None])[0]


def _blank(value) -> bool:
    return value is None or (isinstance(value, float) and pd.isna(value))


def _text(value) -> str:
    return "" if _blank(value) else str(value)


def _whole(amount: float) -> str:
    return f"{'-' if amount < 0 else ''}${abs(amount):,.0f}"


def _fmt(day: date) -> str:
    return f"{day:%a %b} {day.day}"


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


if _load(repo.load_planned_events, allowed, semester) is None:
    shell.notify("info", "Event plans can't be saved on this site yet. The treasurer has to switch the feature on first.")
    st.stop()

profiles = _profiles()
club_term = pd.DataFrame()
if not all_events.empty:
    days = pd.to_datetime(all_events["event_date"], errors="coerce").dt.date
    club_term = all_events[days.map(lambda d: d is not None and not pd.isna(d) and window[0] <= d <= window[1])].copy()
    club_term["day"] = days[club_term.index]

position = _position(semester)
budget, spent = position["budget"], position["spent"]
fallback = _fallback_budget(semester) if budget <= 0 else None
SHARE_KEY = f"event_plan_share_{committee_id}_{semester}"
ASSUMED_KEY = f"event_plan_assumed_{committee_id}_{semester}"
EDITS = f"event_plan_edits_{committee_id}_{semester}"
color = committee_charts.committee_color(committee_id)
S = types.SimpleNamespace()  # what the planner fragment re-reads on every run (see _sync)


def _explainer():
    """The optional 'Explain this' helper, only when it exists and has a key to use."""
    try:
        module = importlib.import_module("ais_fmd.domain.event_explain")
        return module if module.available() else None
    except Exception:  # noqa: BLE001 - no module, no key: the button simply isn't there
        return None


def _rerun_fragment() -> None:
    """Redraw just the planner; on a plain run (tests, first load) redraw the page."""
    try:
        st.rerun(scope="fragment")
    except StreamlitAPIException:
        st.rerun()


# --- What a suggestion knows about itself (W2 adds these; fall back so the page works without them) ----------


def _prof(rec, name: str, default=None):
    value = getattr(rec, name, None)
    if value is None:
        value = getattr(getattr(rec, "profile", None), name, None)
    return default if value is None else value


def _no_cost(rec) -> bool:
    return rec.estimated_cost <= 0 or bool(getattr(rec, "excluded_from_total", False))


def _happens(rec) -> str:
    level = _prof(rec, "happens_level")
    if level in ("reliable", "occasional", "rare"):
        return level
    profile = getattr(rec, "profile", None)
    seen = getattr(profile, "occurrences", None)
    if seen is None:
        return "reliable"
    return "reliable" if seen >= 5 else "occasional" if seen >= 3 else "rare"


def _cost_level(rec) -> str:
    level = _prof(rec, "cost_level")
    if level in ("solid", "rough", "none"):
        return level
    return "none" if _no_cost(rec) else "rough"


def _clock12(text: str | None) -> str | None:
    match = re.match(r"^\s*(\d{1,2}):(\d{2})", text or "")
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def _when(rec) -> str:
    said = _prof(rec, "when_text")
    if said:
        return str(said)
    clock = _clock12(rec.start_time)
    return f"usually {rec.event_date:%A}s" + (f" around {clock}" if clock else "")


def _happens_line(rec) -> str:
    return f"Happens: {_happens(rec)} · {_when(rec)}"


def _cost_line(rec) -> str:
    level = _cost_level(rec)
    if level == "none":
        return "Cost: not known yet"
    low, high = _prof(rec, "cost_low"), _prof(rec, "cost_high")
    count = _prof(rec, "costed_events")
    if low and high and float(high) > 0:
        span = f"usually {_whole(float(low))} to {_whole(float(high))}"
    else:
        span = f"about {_whole(rec.estimated_cost)}"
    return f"Cost: {level} · {span}" + (f" (from {_plural(int(count), 'past event')})" if count else "")


def _evidence_lines(rec) -> list[str]:
    lines = []
    for row in _prof(rec, "evidence_rows", ()) or ():
        try:
            when, name, people, linked, confirmed = row
        except (TypeError, ValueError):
            continue
        day = pd.to_datetime(when, errors="coerce")
        bits = [_fmt(day.date()) if pd.notna(day) else str(when), str(name)]
        if people:
            bits.append(f"{int(people)} people")
        if confirmed:
            bits.append(f"{_whole(float(confirmed))} confirmed")
        elif linked:
            bits.append(f"{_whole(float(linked))} linked, not confirmed")
        else:
            bits.append("no spending linked")
        lines.append(" · ".join(bits))
    return lines


# --- Reading the plan, the suggestions and the budget fresh -------------------------------------


def _edited(rec):
    edit = st.session_state.get(EDITS, {}).get(rec.key, {})
    changes = {}
    if edit.get("date"):
        moved = date.fromisoformat(edit["date"])
        if window[0] <= moved <= window[1]:
            changes["event_date"] = moved
    if not changes:
        return rec
    return dataclasses.replace(rec, **changes)


def _games_frame() -> pd.DataFrame:
    saved = _load(repo.load_game_schedule, semester)
    return saved if saved is not None else pd.DataFrame()


def _games_list() -> list[dict]:
    """The semester's games as the recommender takes them: {date | None, opponent, venue}."""
    frame = _games_frame()
    if frame.empty:
        return []
    out = []
    for row in frame.to_dict("records"):
        when = pd.to_datetime(row.get("game_date"), errors="coerce")
        if str(row.get("sport") or "football") != "football":
            continue   # tailgates and watch parties are football's
        out.append({"date": when.date() if pd.notna(when) else None, "opponent": row.get("opponent"),
                    "venue": row.get("venue")})
    return out


def _sync() -> None:
    planned = _load(repo.load_planned_events, allowed, semester)
    S.planned = planned if planned is not None else pd.DataFrame()
    S.rows = [] if S.planned.empty else [
        {k: (None if _blank(v) else v) for k, v in row.items()} for row in S.planned.to_dict("records")]
    S.planned_cost = float(sum(float(r.get("estimated_cost") or 0) for r in S.rows))
    # Only events still to come: one that has happened is in `spent` by now.
    S.ahead = event_ideas.projection(budget, spent, S.planned, today=TODAY)["ahead"]
    S.in_plan = {str(r["suggestion_key"]) for r in S.rows if r.get("suggestion_key")}
    settings = _load(repo.load_event_plan_settings, int(committee_id), semester) or {}
    S.saved_share = float(settings.get("budget_share", DEFAULT_SHARE))
    S.dismissed = {str(k) for k in settings.get("dismissed_keys") or []}
    S.share = float(st.session_state.get(SHARE_KEY, round(S.saved_share * 100))) / 100
    if budget > 0:
        S.planning_budget = budget
    else:
        S.planning_budget = float(st.session_state.get(ASSUMED_KEY, float(fallback[1]) if fallback else 0.0))
    show_one_offs = bool(st.session_state.get(f"event_plan_one_offs_{committee_id}", False))
    show_free = bool(st.session_state.get(f"event_plan_free_{committee_id}", False))
    accepted = inspect.signature(recommender.recommend).parameters
    extra = {"include_one_offs": show_one_offs} if "include_one_offs" in accepted else {}
    if "include_free" in accepted:
        extra["include_free"] = show_free
    S.games = _games_list()
    if "games" in accepted:
        extra["games"] = S.games
    recs: list = []
    if profiles:
        recs = recommender.recommend(
            profiles, semester, window,
            planned=S.planned if not S.planned.empty else None,
            dismissed=frozenset(S.dismissed),
            club_events=club_term if not club_term.empty else None,
            **extra,
        )
    recs = [_edited(r) for r in recs]
    S.fit = recommender.fit_to_budget(recs, S.planning_budget, S.share, planned_cost=spent + S.ahead)
    S.recs = sorted(S.fit.recommendations or recs, key=lambda r: (r.event_date, r.title))
    S.by_key = {r.key: r for r in S.recs}
    S.explainer = _explainer()
    st.session_state["_event_plan_ctx"] = {"rows": S.rows, "by_key": S.by_key}


def _wk(key: str) -> str:
    return hashlib.md5(key.encode("utf-8")).hexdigest()[:10]


def _dot() -> str:
    t = theme.tokens()
    return (f'<span aria-hidden="true" style="display:inline-block;width:8px;height:8px;border-radius:50%;'
            f'background:{t.WARNING};margin-right:5px"></span>')


# --- Doing things: save, undo, announce --------------------------------------------------------


def _say(text: str, *, toast: bool = True) -> None:
    if toast:
        st.toast(shell.money_safe(text))
    st.session_state[ANNOUNCE_KEY] = text


def _set_undo(kind: str, label: str, **data) -> None:
    st.session_state[UNDO_KEY] = {"kind": kind, "label": label, **data}


_ROW_FIELDS = ("event_date", "title", "kind", "estimated_cost", "expected_attendance", "start_time", "end_time",
               "location", "fixed_cost", "per_head_cost", "source", "suggestion_key", "note", "cost_items")


def _row_snapshot(row: dict) -> dict:
    snap = {k: row.get(k) for k in _ROW_FIELDS}
    if snap.get("event_date") is not None:
        snap["event_date"] = str(snap["event_date"])[:10]
    return snap


def _save_settings(new_dismissed: set[str]) -> bool:
    share = float(st.session_state.get(SHARE_KEY, round(S.saved_share * 100))) / 100
    result = repo.save_event_plan_settings(
        int(committee_id), semester, {"budget_share": share, "dismissed_keys": sorted(new_dismissed)}, allowed, identity.email)
    if result.error:
        shell.notify("warning", result.error)
        return False
    return True


def _save_share() -> None:
    fresh = _load(repo.load_event_plan_settings, int(committee_id), semester) or {}
    result = repo.save_event_plan_settings(
        int(committee_id), semester,
        {"budget_share": st.session_state[SHARE_KEY] / 100, "dismissed_keys": list(fresh.get("dismissed_keys") or [])},
        allowed, identity.email,
    )
    if result.error:
        st.toast(result.error)


def _pick_many(recs: list, label: str) -> int:
    """Add suggestions to the plan; remember how to take them back. Returns how many were added."""
    before = {r.key: dict(st.session_state.get(EDITS, {}).get(r.key, {})) for r in recs}
    pids = []
    for rec in recs:
        result, pid = repo.save_planned_event(int(committee_id), semester, rec.as_planned_event(), allowed, identity.email)
        if result.error:
            shell.notify("warning", result.error)
            break
        pids.append(pid)
        st.session_state.get(EDITS, {}).pop(rec.key, None)
    if pids:
        _set_undo("added", label, pids=pids, edits=before)
    return len(pids)


def _undo() -> None:
    undo = st.session_state.pop(UNDO_KEY, None)
    if not undo:
        return
    kind, ok = undo["kind"], True
    if kind == "revert":
        result, _ = repo.save_planned_event(
            int(committee_id), semester, {"planned_event_id": undo["pid"], **undo["fields"]}, allowed, identity.email)
        ok = not result.error
    elif kind == "ghost":
        edit = st.session_state.setdefault(EDITS, {}).setdefault(undo["key"], {})
        if undo["prev"]:
            edit["date"] = undo["prev"]
        else:
            edit.pop("date", None)
    elif kind == "added":
        for pid in undo["pids"]:
            ok = not repo.delete_planned_event(int(pid), allowed, identity.email).error and ok
        st.session_state.setdefault(EDITS, {}).update(undo.get("edits", {}))
    elif kind == "deleted":
        result, _ = repo.save_planned_event(int(committee_id), semester, undo["row"], allowed, identity.email)
        ok = not result.error
    elif kind == "skipped":
        ok = _save_settings(set(undo["before"]))
    if ok:
        _say(f"Undid: {undo['label']}.")
    else:
        shell.notify("warning", "Couldn't undo that.")
    _rerun_fragment()


def _row(ref: object) -> dict | None:
    """The planned row called `ref`, also when it was drawn under the temporary id of a save in progress."""
    wanted = outbox.real_id(int(ref)) if re.fullmatch(r"-?\d+", str(ref)) else None
    return next((r for r in S.rows if int(r["planned_event_id"]) == wanted), None)


def _move(event: cal.CalendarEvent) -> None:
    kind, _, ref = (event.id or "").partition(":")
    if event.date is None or not window[0] <= event.date <= window[1]:
        _say(f"That day isn't in {semester} ({_fmt(window[0])} to {_fmt(window[1])}).")
        return
    if kind == "s" and ref in S.by_key:
        rec = S.by_key[ref]
        if rec.event_date == event.date:
            return
        prev = st.session_state.get(EDITS, {}).get(ref, {}).get("date")
        st.session_state.setdefault(EDITS, {}).setdefault(ref, {})["date"] = event.date.isoformat()
        _set_undo("ghost", f"moved the {rec.title} suggestion", key=ref, prev=prev)
        _say(f"Moved the suggestion to {_fmt(event.date)}. It isn't in your plan until you add it.")
        _rerun_fragment()
    if kind == "p":
        row = _row(ref)
        if row is None or str(row.get("event_date"))[:10] == event.date.isoformat():
            return
        result, _ = repo.save_planned_event(
            int(committee_id), semester, {"planned_event_id": int(row["planned_event_id"]), "event_date": event.date.isoformat()},
            allowed, identity.email)
        if result.error:
            shell.notify("warning", result.error)
            return
        _set_undo("revert", f"moved {row['title']}", pid=int(row["planned_event_id"]), fields={"event_date": str(row.get("event_date"))[:10]})
        _say(f"Moved {row['title']} to {_fmt(event.date)}.")
        _rerun_fragment()


def _from_calendar(event: cal.CalendarEvent):
    """Act on what happened on the calendar; return a dialog to open, if any."""
    kind, _, ref = (event.id or "").partition(":")
    if event.type == "add":
        return ("new", event.date.isoformat()) if can_edit and event.date else None
    if event.type == "open":
        if kind == "p":
            return ("planned", ref)
        if kind == "c":
            return ("club", ref)
        return ("suggested", ref) if kind == "s" and ref in S.by_key else None
    if not can_edit:
        return None
    if event.type == "move":
        _move(event)
    elif event.type == "pick" and kind == "s" and ref in S.by_key:
        return ("suggested", ref)   # filled in, ready to change before it is added
    return None


def _skip(recs: list, label: str) -> None:
    before = sorted(S.dismissed)
    if _save_settings(S.dismissed | {r.key for r in recs}):
        _set_undo("skipped", label, before=before)
        _say(f"Skipped {label.removeprefix('skipped ')}. Undo last change brings it back.")
        _rerun_fragment()


# --- The top: budget, spent, planned, left ---------------------------------------------------


def _bar_markup(total: float, used: float, ahead: float, target: float) -> str:
    """One bar the length of the budget: spent (solid), planned (striped: not spent yet), left (empty)."""
    t = theme.tokens()
    scale = max(total, used + ahead, 1.0)
    pct = lambda amount: max(0.0, min(100.0, amount / scale * 100))  # noqa: E731
    left = total - used - ahead
    stripes = (f"repeating-linear-gradient(135deg,{t.ACCENT} 0 6px,"
               f"color-mix(in srgb,{t.ACCENT} 62%,{t.CARD}) 6px 12px)")
    aria = (f"Of a {_whole(total)} budget: {_whole(used)} spent, {_whole(ahead)} planned, "
            + (f"{_whole(left)} left." if left >= 0 else f"over by {_whole(-left)}."))
    tick = pct(target)
    shift = "0" if tick < 12 else "-100%" if tick > 88 else "-50%"
    return (
        f'<div class="ais-plan-bar" role="img" aria-label="{escape(aria, quote=True)}">'
        f'<div class="track"><i style="width:{pct(used):.2f}%;background:{t.INK}"></i>'
        f'<i style="width:{pct(ahead):.2f}%;background:{stripes}"></i></div>'
        f'<div class="tick" style="left:{tick:.2f}%"></div>'
        f'<div class="ticklabel" style="left:{tick:.2f}%;transform:translateX({shift})">'
        f'Plan up to here ({S.share:.0%})</div></div>')


def _figure(label: str, amount: float, swatch: str, tip: str, *, big: bool = False, warn: bool = False) -> str:
    t = theme.tokens()
    value = f'<span style="color:{t.WARNING}">{_whole(amount)}</span>' if warn else _whole(amount)
    return (f'<div class="fig{" big" if big else ""}"><span class="lab">'
            f'<i aria-hidden="true" style="{swatch}"></i>{escape(label)} {shell.tip(tip)}</span><b>{value}</b></div>')


def _top() -> None:
    t = theme.tokens()
    total, target = S.planning_budget, S.fit.target
    assumed = budget <= 0
    left, room = total - spent - S.ahead, target - spent - S.ahead
    if not assumed:
        source = f"Set by the treasurer for {semester}."
    elif fallback and abs(total - float(fallback[1])) < 0.005:
        source = f"No budget is set for {semester} yet, so this is what {title} had in {fallback[0]}."
    else:
        source = "The figure you typed under Budget settings. It isn't saved as a budget."
    with shell.card("event-plan-fit", order=1):
        if total > 0:
            stripe = (f"background:repeating-linear-gradient(135deg,{t.ACCENT} 0 3px,"
                      f"color-mix(in srgb,{t.ACCENT} 55%,{t.CARD}) 3px 6px)")
            shell.html(
                '<div class="ais-plan-figs">'
                + _figure("Budget (assumed)" if assumed else "Budget", total, "display:none", source)
                + _figure("Spent", spent, f"background:{t.INK}",
                          f"Charges already booked to {title} in {semester}.")
                + _figure("Planned", S.ahead, stripe,
                          "What the events still to come should cost. Nothing here has been spent yet. Once an "
                          "event's day passes, its real charges count under Spent instead.")
                + _figure("Left" if left >= 0 else "Over budget", abs(left),
                          f"background:{t.SUBTLE};box-shadow:inset 0 0 0 1px {t.INK_MUTE}",
                          "Budget, less what is spent and what is planned.", big=True, warn=left < 0)
                + "</div>" + _bar_markup(total, spent, S.ahead, target))
            if left < 0:
                words = "Your plan costs more than the budget. Move, trim or remove something."
            elif room < 0:
                words = (f"{_whole(-room)} past the {S.share:.0%} mark. It still fits the budget, "
                         "with less kept for surprises.")
            else:
                words = f"You can plan about {_whole(room)} more."
            shell.html(f'<div class="ais-plan-say">{escape(words)} '
                       + shell.tip(f"Plans stop at {S.share:.0%} of the budget, so {1 - S.share:.0%} is kept for charges "
                                   "nobody planned. Change the share under Budget settings.") + "</div>")
        else:
            shell.say("**Type a budget under Budget settings to see how much you can plan.**")
        missing = sum(1 for r in S.rows if float(r.get("estimated_cost") or 0) <= 0)
        if missing:
            shell.html(f'<div style="font-size:.85rem;color:{t.INK_SOFT}">{_dot()}{_plural(missing, "planned event")} '
                       f'{"has" if missing == 1 else "have"} no cost yet, so Planned is low.</div>')
        with st.expander("Budget settings", expanded=total <= 0 and assumed):
            if assumed:
                st.number_input(
                    "Budget to plan against", min_value=0.0, max_value=1_000_000.0, step=100.0, format="%.2f",
                    value=float(fallback[1]) if fallback else 0.0, key=ASSUMED_KEY,
                    help="Just for planning here. It isn't saved as a budget.")
            st.slider(
                "Share of the budget to plan", min_value=0, max_value=100, step=5, format="%d%%",
                value=int(round(S.saved_share * 100)), key=SHARE_KEY, on_change=_save_share, disabled=not can_edit,
                help=f"The rest is kept for charges nobody planned. The default is {DEFAULT_SHARE:.0%}.",
            )


# --- The calendar column ------------------------------------------------------------------------


def _meta(cost_text: str, people, over: bool = False) -> str:
    bits = (["Over budget"] if over else []) + [cost_text] + ([f"~{int(people)} people"] if people else [])
    return " · ".join(bits)


def _detail(cost_text: str, people) -> str:
    return cost_text + (f", about {int(people)} people" if people else "")


def _items() -> list[cal.CalendarItem]:
    items = []
    linked = {plan_costs.club_event_id(k) for k in S.in_plan}
    for row in S.rows:
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        if pd.isna(day):
            continue
        cost = float(row.get("estimated_cost") or 0)
        text = _whole(cost) if cost > 0 else "No cost yet"
        people = row.get("expected_attendance")
        club = plan_costs.club_event_id(row.get("suggestion_key"))
        items.append(cal.CalendarItem(
            key=f"c:{club}" if club else f"s:{row['suggestion_key']}" if row.get("suggestion_key")
            else f"p:{outbox.first_id(int(row['planned_event_id']))}",
            id=f"p:{int(row['planned_event_id'])}", date=day.date(), title=str(row["title"]), meta=_meta(text, people),
            color=color, state=cal.PLANNED, warn=cost <= 0, detail=_detail(text.lower() if cost <= 0 else text, people),
            tip=f"Planned: {row['title']}. Drag to move, click to edit."))
    for rec in S.recs if st.session_state.get(SHOW_KEY) else []:
        nocost = _no_cost(rec)
        text = "No cost yet" if nocost else _whole(rec.estimated_cost)
        items.append(cal.CalendarItem(
            id=f"s:{rec.key}", date=rec.event_date, title=rec.title,
            meta=_meta(text, rec.expected_attendance, not rec.within_budget), warn=nocost,
            detail=_detail(text.lower() if nocost else text, rec.expected_attendance),
            color=color, state=cal.SUGGESTED if rec.within_budget else cal.SUGGESTED_OVER,
            tip=f"Suggestion, not planned yet: {rec.reason}"))
    for event in club_term.itertuples():
        if int(event.event_id) in linked:
            continue   # it is in the plan: one chip, not two
        items.append(cal.CalendarItem(
            id=f"c:{event.event_id}", date=event.day, title=str(event.title),
            meta=(_clock12(event.start_time) or event.start_time) if isinstance(event.start_time, str) else "",
            color=committee_charts.committee_color(int(event.committee_id) if pd.notna(event.committee_id) else None),
            state=cal.CLUB, tip=f"On the club calendar: {event.title}. Click to add costs."))
    return items


def _tools() -> None:
    """Above the calendar: the suggestions switch and Undo."""
    show, undo = st.columns([3, 1.6], vertical_alignment="center")
    show.toggle(f"Show suggestions ({len(S.recs)})", key=SHOW_KEY, disabled=not S.recs,
                help="Draws the suggestions on the calendar as dashed events. Click + on one to add it. "
                     "Drag any event to move it, or click it to edit.")
    if not can_edit:
        return
    pending = st.session_state.get(UNDO_KEY)
    if undo.button("Undo last change", key="event_plan_undo_btn", icon=":material/undo:", disabled=not pending,
                   help=f"Undo: {pending['label']}" if pending else "Nothing to undo yet.", width="stretch"):
        _undo()


def _plan_list() -> object:
    to_open = None
    head_left, head_right = st.columns([3, 1], vertical_alignment="center")
    head_left.markdown(f"#### Your plan · {_plural(len(S.rows), 'event')}, "
                       f"{format_currency(S.planned_cost)}".replace("$", "\\$"))
    if can_edit and head_right.button("Add event", icon=":material/add:", key="event_plan_new"):
        to_open = ("new", None)
    if not S.rows:
        shell.say(f"Nothing planned for {semester} yet. Click a day on the calendar, or turn on suggestions.", caption=True)
    for row in sorted(S.rows, key=lambda r: (_text(r.get("event_date")) or "9999", str(r["title"]))):
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        cost = float(row.get("estimated_cost") or 0)
        cells = st.columns([3, 1.4, 1.1, 1.3, 0.9], vertical_alignment="center")
        cells[0].markdown(f"**{escape(str(row['title']))}**" + (" · from the club calendar" if plan_costs.club_event_id(row.get("suggestion_key")) else
                                                                     " · from suggestions" if row.get("source") == "suggested" else ""))
        cells[1].caption(_fmt(day.date()) if pd.notna(day) else "Not dated yet")
        cells[2].caption(f"~{int(row['expected_attendance'])} people" if row.get("expected_attendance") else "")
        if cost > 0:
            items = row.get("cost_items") or []
            cells[3].caption((format_currency(cost) + (f" ({_plural(len(items), 'item')})" if items else "")).replace("$", "\\$"))
        else:
            with cells[3]:
                shell.html(f'<span style="font-size:.85rem;color:{theme.tokens().INK_SOFT}">{_dot()}No cost yet</span>')
        if cells[4].button("Edit" if can_edit else "View", key=f"event_plan_edit_{row['planned_event_id']}"):
            to_open = ("planned", str(row["planned_event_id"]))
    return to_open


# --- The suggestions column ---------------------------------------------------------------------


def _pick_one(rec) -> None:
    if _pick_many([rec], f"added {rec.title}"):
        _say(f"Added {rec.title} to your plan.")
        _rerun_fragment()


def _actions(rec, *, primary: bool) -> None:
    """Add as it is, look at it first, or skip it."""
    wk = _wk(rec.key)
    add, edit, skip = st.columns(3)
    if add.button("Add", key=f"event_plan_pick_{wk}", disabled=not can_edit, width="stretch",
                  type="primary" if primary else "secondary"):
        _pick_one(rec)
    if edit.button("Edit", key=f"event_plan_open_{wk}", width="stretch", help="Change the date, people or cost first."):
        S.open_next = ("suggested", rec.key)
    if skip.button("Skip", key=f"event_plan_skip_{wk}", disabled=not can_edit, width="stretch"):
        _skip([rec], f"skipped {rec.title}")


def _instance(rec) -> None:
    """One date of a kind that is suggested more than once."""
    tba = bool(getattr(rec, "date_tba", False))
    st.caption((f"**{rec.title}** · " if rec.kind in event_ideas.GAME_KINDS else "")
               + f"**{'Date TBA' if tba else _fmt(rec.event_date)}**"
               + (f" · ~{int(rec.expected_attendance)} people" if rec.expected_attendance else "")
               + (" · no cost yet" if _no_cost(rec) else f" · about {_whole(rec.estimated_cost)}").replace("$", "\\$"))
    _actions(rec, primary=False)


def _explain_block(rec) -> None:
    """'Explain this': only when the helper exists; the answer is cached per suggestion."""
    if S.explainer is None:
        return
    cache = st.session_state.setdefault(EXPLAINED_KEY, {})
    if st.button("Explain this", key=f"event_plan_explain_{_wk(rec.key)}", type="tertiary", icon=":material/help:"):
        with st.spinner("Working out why this was suggested..."):
            try:
                text = S.explainer.explain(rec, actor=identity.email, backend=repo.backend())
            except Exception:  # noqa: BLE001 - an explanation is a nicety, never an error page
                text = None
        if text:
            cache[rec.key] = str(text)
        else:
            st.caption("No explanation is available right now.")
    if cache.get(rec.key):
        shell.say(escape(cache[rec.key]), caption=True)


def _kind_card(kind: str, group: list, tag: str, tier: str) -> None:
    """One card per kind: dates, the two plain lines, Add and Skip on its face, the editing underneath."""
    group = sorted(group, key=lambda r: r.event_date)
    lead = group[0]
    t = theme.tokens()
    costed = [r for r in group if not _no_cost(r)]
    total = sum(r.estimated_cost for r in costed)
    chips = "".join(
        f'<span style="display:inline-block;margin:2px 4px 0 0;padding:1px 7px;border-radius:9px;'
        f'background:{t.SUBTLE};color:{t.INK_SOFT};font-size:.72rem">{"Date TBA" if getattr(r, "date_tba", False) else f"{r.event_date:%b} {r.event_date.day}"}</span>'
        for r in group)
    ok = all(r.within_budget for r in group)
    check = next((str(_prof(r, "check_reason")) for r in group if _prof(r, "check_reason")), None)
    line_style = f'font-size:.8rem;color:{t.INK_SOFT};margin-top:2px'
    with st.container(border=True):
        shell.html(
            f'<div style="display:flex;justify-content:space-between;gap:8px"><b>{escape(kind)}'
            f'{f" · {len(group)} this semester" if len(group) > 1 else ""}</b>'
            f'{shell.pill("fits" if ok else "over budget", "on track" if ok else "over")}</div>'
            f'<div>{chips}</div>'
            f'<div style="{line_style}">{escape(_happens_line(lead))}</div>'
            f'<div style="{line_style}">{escape(_cost_line(lead))}</div>'
            + (f'<div style="{line_style}">{shell.pill("Check this", "warn")} {escape(check)}</div>' if check else ""))
        if not costed:
            shell.html(f'<div style="{line_style}">{_dot()}No cost yet, left out of the totals</div>')
        else:
            left_out = len(group) - len(costed)
            shell.say(f"About {format_currency(total)}" + (" in all" if len(group) > 1 else "")
                      + (f" · {_plural(left_out, 'date')} with no cost yet left out" if left_out else ""), caption=True)
        if len(group) == 1:
            _actions(lead, primary=True)
        elif can_edit:
            go, skip = st.columns(2) if tier != "rare" else (None, st.container())
            if go is not None and go.button(f"Add all {len(group)}", key=f"event_plan_group_{tag}_{_wk(kind)}",
                                            width="stretch"):
                added = _pick_many(group, f"added {len(group)} {kind} events")
                if added:
                    _say(f"Added {added} {kind} events to your plan.")
                    _rerun_fragment()
            if skip.button(f"Skip all {len(group)}", key=f"event_plan_groupskip_{tag}_{_wk(kind)}", width="stretch"):
                _skip(group, f"skipped {len(group)} {kind} events")
        _explain_block(lead)
        # Streamlit can't nest expanders, and the over-budget cards already sit in one.
        evidence = _evidence_lines(lead)
        if len(group) > 1:
            with (st.container() if tag == "over" else st.expander("Each date")):
                for rec in group:
                    _instance(rec)
        if evidence:
            with (st.container() if tag == "over" else st.expander("Past events")):
                shell.html('<ul style="margin:0;padding-left:1.1rem;font-size:.82rem">'
                           + "".join(f"<li>{escape(line)}</li>" for line in evidence) + "</ul>")


def _by_kind(rows: list) -> list[tuple[str, list]]:
    groups: dict[str, list] = {}
    for rec in rows:
        groups.setdefault(rec.kind or rec.title, []).append(rec)
    return sorted(groups.items(), key=lambda kv: (-max(r.priority for r in kv[1]), kv[0]))


TIERS = (("reliable", "Staples"), ("occasional", "Occasional"), ("rare", "Tried once or twice"))


def _bulk(fitting: list) -> tuple[list, str]:
    """What 'Add all that fit' adds, and one honest sentence about what it leaves out."""
    addable, no_cost, to_check, rare = [], 0, 0, 0
    for r in fitting:
        if _no_cost(r):
            no_cost += 1
        elif _prof(r, "check_reason"):
            to_check += 1
        elif _happens(r) == "rare":
            rare += 1
        else:
            addable.append(r)
    left = [f"{no_cost} with no cost"] if no_cost else []
    left += [f"{to_check} to check"] if to_check else []
    left += [f"{rare} tried once or twice"] if rare else []
    return addable, ("Leaves out " + " and ".join([", ".join(left[:-1]), left[-1]] if len(left) > 1 else left) + "."
                     if left else "")


_FETCH_PENDING = "event_plan_games_fetch"


def _save_games(rows: list[dict], what: str) -> bool:
    result = repo.save_game_schedule(semester, rows, identity.email)
    if result.error:
        shell.notify("warning", result.error)
        return False
    _say(what)
    return True


def _basketball_days(games: list[dict]) -> None:
    """Men's basketball at home against the SEC or a ranked team; one click starts an event on that day."""
    st.markdown(f"**Men's basketball at home** ({len(games)})", help=game_schedule.basketball_note())
    with st.container(key="event_plan_games", gap="xsmall"):
        for game in games:
            ref = f"game:{game['date'].isoformat()}"
            planned = next((r for r in S.rows if r.get("suggestion_key") == ref), None)
            rank = f"No. {game['rank']} " if game["rank"] else ""
            clock = _clock12(game["time"])
            label = (f"{'✓ ' if planned else ''}{_fmt(game['date'])} · {'**' if rank else ''}{rank}{game['opponent']}"
                     f"{'**' if rank else ''}" + (f" · {clock}" if clock else ""))
            if st.button(label, key=f"event_plan_game_{game['date'].isoformat()}", width="stretch",
                         disabled=not can_edit and planned is None,
                         help="In your plan. Click to edit." if planned else "Plan something around this game."):
                S.open_next = ("planned", str(planned["planned_event_id"])) if planned else ("new", ref)


def _game_days() -> None:
    """The semester's games. Football ones decide where tailgates and watch parties go; the treasurer fetches those."""
    football = game_schedule.is_football_semester(semester)
    hoops = game_schedule.basketball_home_games(*window)
    if not football:
        with st.expander(f"Game days · {len(hoops)}" if hoops else "Game days", expanded=bool(hoops)):
            if hoops:
                _basketball_days(hoops)
            else:
                shell.say("No games listed for this semester yet.", caption=True)
        return
    frame = _games_frame()
    label = f"Game days · {len(frame)}" if len(frame) else "Game days"
    with st.expander(label, expanded=frame.empty):
        if hoops:
            _basketball_days(hoops)
            st.markdown("**Football**")
        if frame.empty:
            shell.say("No game schedule yet. Ask the treasurer to fetch it." if not identity.can_write else
                      "No game schedule yet. Fetch it once with AI, or type the games in below.", caption=True)
        else:
            shown = pd.DataFrame({
                "Date": [(_fmt(d.date()) if pd.notna(d) else "Date TBA")
                         for d in pd.to_datetime(frame["game_date"], errors="coerce")],
                "Opponent": frame["opponent"],
                "Where": frame["venue"].map({"home": "Home", "away": "Away", "neutral": "Neutral site"}).fillna("Home")})
            st.dataframe(shown, hide_index=True, width="stretch")
            how = {"ai": "fetched with AI", "seed": "loaded with the sandbox data", "manual": "typed in"}
            sources = sorted({how.get(str(s), str(s)) for s in frame["source"]})
            fetched = pd.to_datetime(frame["fetched_at"], errors="coerce").max()
            shell.say(f"Tailgates go on home games and watch parties on away games. Schedule {' and '.join(sources)}"
                      + (f", {fetched:%b} {fetched.day}" if pd.notna(fetched) else "") + ".", caption=True)
        if not identity.can_write:
            return
        if st.button("Fetch with AI", key="event_plan_games_fetch_btn", disabled=identity.read_only,
                     help="One AI call that searches the web for the Gators football schedule. Replaces this list."):
            with st.spinner("Looking up the schedule"):
                found = game_schedule.fetch_schedule(semester, actor=identity.email, backend=repo.backend())
            if not found:
                shell.notify("info", "The AI schedule lookup isn't available here (or found nothing). "
                                     "Type the games in below instead.")
            elif _save_games([{"game_date": g["date"].isoformat() if g["date"] else None, "opponent": g["opponent"],
                               "venue": g["venue"], "sport": "football", "source": "ai"} for g in found],
                             f"Saved {_plural(len(found), 'game')} for {semester}."):
                _rerun_fragment()
        edit_frame = pd.DataFrame({
            "Date": pd.to_datetime(frame["game_date"], errors="coerce").dt.date if len(frame) else pd.Series([], dtype=object),
            "Opponent": frame["opponent"] if len(frame) else pd.Series([], dtype=str),
            "Where": frame["venue"] if len(frame) else pd.Series([], dtype=str)})
        shell.say("Fix or add games. Leave the date empty when it isn't announced yet.", caption=True)
        edited = st.data_editor(
            edit_frame, num_rows="dynamic", hide_index=True, width="stretch", key=f"event_plan_games_edit_{semester}",
            disabled=identity.read_only,
            column_config={
                "Date": st.column_config.DateColumn("Date", min_value=window[0], max_value=window[1]),
                "Opponent": st.column_config.TextColumn("Opponent", max_chars=60),
                "Where": st.column_config.SelectboxColumn("Where", options=["home", "away", "neutral"], default="home")})
        if st.button("Save games", key="event_plan_games_save", disabled=identity.read_only):
            rows = [{"game_date": None if pd.isna(r["Date"]) else pd.Timestamp(r["Date"]).date().isoformat(),
                     "opponent": r["Opponent"], "venue": r["Where"] if isinstance(r["Where"], str) else "home",
                     "sport": "football", "source": "manual"}
                    for r in edited.to_dict("records") if isinstance(r["Opponent"], str) and r["Opponent"].strip()]
            if _save_games(rows, f"Saved {_plural(len(rows), 'game')} for {semester}."):
                _rerun_fragment()


def _idea_list() -> None:
    """Membership only: ideas from the committee's idea sheet that were never done, each a manual add."""
    if int(committee_id) != 5:
        return
    season = semester.split(" ")[0].title()
    ideas = _load(repo.load_event_ideas, int(committee_id), season)
    if ideas is None or ideas.empty:
        return
    todo = ideas[~ideas["done"].astype(bool)]
    if todo.empty:
        return
    with st.expander(f"From your idea list ({len(todo)})"):
        for i, idea in enumerate(todo["idea"].tolist()):
            if st.button(f"Plan: {idea}", key=f"event_plan_idea_{_wk(idea)}_{i}", disabled=not can_edit, width="stretch"):
                S.open_next = ("new", f"idea:{idea}")


def _suggestions() -> None:
    recs = S.recs
    _game_days()
    st.markdown(f"#### Suggestions · {len(recs)}",
                help="From what this committee held before: when it usually happens, how many come and what it cost. "
                     "Nothing is planned until you add it.")
    if not profiles:
        shell.say(
            f"{escape(title)} has no past events with a date to learn from yet, so there's nothing to suggest. "
            "You can still add events by hand: click a day on the calendar, or use Add event.", caption=True)
    elif not recs:
        shell.say("Every suggestion for this semester is planned or skipped.", caption=True)
    st.toggle("Show one-off ideas", key=f"event_plan_one_offs_{committee_id}",
              help="Things the committee did only once. Off by default.")
    free_count = sum(1 for p in profiles if getattr(p, "free_event", False))
    if free_count:
        st.toggle(f"Show free outings ({free_count})", key=f"event_plan_free_{committee_id}",
                  help="Things with no spending ever recorded, like a game outing. Off by default.")
    _idea_list()
    fitting = [r for r in recs if r.within_budget]
    addable, left_out = _bulk(fitting)
    bulk_total = sum(r.estimated_cost for r in addable)
    all_left, restore_right = st.columns(2)
    if all_left.button(f"Add all that fit ({len(addable)})", key="event_plan_add_all",
                       type="primary", disabled=not can_edit or not addable, width="stretch",
                       help=f"{format_currency(bulk_total)} in all. {left_out} Undo last change takes them all back.".strip()):
        added = _pick_many(addable, f"added {len(addable)} suggestions")
        if added:
            _say(f"Added {_plural(added, 'event')} to your plan.")
            _rerun_fragment()
    if restore_right.button(f"Restore skipped ({len(S.dismissed)})", key="event_plan_restore",
                            disabled=not can_edit or not S.dismissed, width="stretch"):
        before = sorted(S.dismissed)
        if _save_settings(set()):
            _set_undo("skipped", "restored the skipped suggestions", before=before)
            _rerun_fragment()
    with st.container(height=760, border=False):
        tabs = st.tabs([label for _, label in TIERS])
        for (tier, label), tab in zip(TIERS, tabs):
            with tab:
                rows = [r for r in recs if _happens(r) == tier]
                if not rows:
                    shell.say("Nothing here.", caption=True)
                    continue
                ok_rows = [r for r in rows if r.within_budget]
                over = [r for r in rows if not r.within_budget]
                shell.say(f"{_plural(len(rows), 'suggestion')}"
                          + (" · no bulk add: these happened once or twice" if tier == "rare" else ""), caption=True)
                for kind, group in _by_kind(ok_rows):
                    _kind_card(kind, group, f"fit_{tier}", tier)
                if over:
                    with st.expander(f"Over the budget ({len(over)})"):
                        for kind, group in _by_kind(over):
                            _kind_card(kind, group, "over", tier)


# --- The editor dialog -----------------------------------------------------------------

def _time_of(text: object) -> time | None:
    match = re.match(r"^\s*(\d{1,2}):(\d{2})", _text(text))
    try:
        return time(int(match.group(1)), int(match.group(2))) if match else None
    except ValueError:
        return None


def _refresh() -> None:
    """Redraw the open dialog; on a plain run (tests) redraw the page."""
    _rerun_fragment()


DIALOG = "event_plan_dialog_"


def _forget_dialog() -> None:
    """The dialog closed: what was typed in it goes, so opening it again starts from what is saved."""
    for key in [k for k in st.session_state if str(k).startswith(DIALOG)]:
        st.session_state.pop(key, None)


def _past_costs(kind: str | None) -> list[tuple[str, float]]:
    """What this kind of event cost before: the usual figure, then the last few, newest first."""
    profile = next((p for p in profiles if kind and getattr(p, "kind", None) == kind), None)
    if profile is None:
        return []
    out = []
    usual = float(profile.fixed_cost or 0) + float(profile.per_head_cost or 0) * int(profile.median_attendance or 0)
    if usual > 0:
        out.append(("Usual", round(usual, 2)))
    seen = []
    for row in getattr(profile, "evidence_rows", ()) or ():
        when, _, _, linked, confirmed = row
        day, cost = pd.to_datetime(when, errors="coerce"), float(confirmed or linked or 0)
        if pd.notna(day) and cost > 0:
            seen.append((day, cost))
    return out + [(f"{day:%b %Y}", round(cost, 2)) for day, cost in sorted(seen, reverse=True)[:3]]


def _use_cost(key: str, amount: float) -> None:
    st.session_state[key] = float(amount)


def _add_item(key: str, count: int) -> None:
    rows = st.session_state[key]
    rows.append({"uid": max([r["uid"] for r in rows], default=0) + 1, "name": "", "each": 0.0, "count": max(int(count), 1)})


def _drop_item(key: str, uid: int) -> None:
    st.session_state[key] = [r for r in st.session_state[key] if r["uid"] != uid]


def _cost_editor(prefix: str, base: dict, kind: str | None, people: int, locked: bool) -> tuple[float, list[dict]]:
    """A rough figure, or a list of things to buy that adds itself up. Returns (estimate, items)."""
    items_key, rough_key = prefix + "items", prefix + "rough"
    if items_key not in st.session_state:
        st.session_state[items_key] = [{"uid": n, **item} for n, item in enumerate(plan_costs.clean_items(base["items"]), 1)]
    rows = st.session_state[items_key]
    st.session_state.setdefault(rough_key, float(base["cost"]))
    rough = st.number_input("Rough cost", min_value=0.0, max_value=event_ideas.MAX_COST, step=10.0, format="%.2f",
                            key=rough_key, disabled=locked or bool(rows),
                            help="Your best guess is fine. If you itemize below, the items' total is used instead.")
    past = [] if rows else _past_costs(kind)
    if past and not locked:
        with st.container(horizontal=True, vertical_alignment="center", key=prefix + "past"):
            st.caption(f"{kind} before:")
            for n, (label, amount) in enumerate(past):
                st.button(f"{label} {_whole(amount)}".replace("$", "\\$"), key=f"{prefix}past_{n}",
                          on_click=_use_cost, args=(rough_key, amount), help="Use this figure")
    items = []
    with st.expander(f"Itemize the cost ({len(rows)})" if rows else "Itemize the cost", expanded=bool(rows)):
        for n, row in enumerate(rows):
            uid = row["uid"]
            with st.container(key=f"{prefix}item_{uid}"):
                name_col, each_col, count_col, sum_col, drop_col = st.columns([3, 1.7, 1.4, 1.2, .7],
                                                                              vertical_alignment="bottom")
                shown = "visible" if n == 0 else "collapsed"
                name = name_col.text_input("Item", value=row["name"], placeholder="Pizza", max_chars=plan_costs.MAX_NAME,
                                           key=f"{prefix}name_{uid}", label_visibility=shown, disabled=locked)
                each = each_col.number_input("Price each", min_value=0.0, max_value=plan_costs.MAX_EACH, step=1.0,
                                             format="%.2f", value=float(row["each"]), key=f"{prefix}each_{uid}",
                                             label_visibility=shown, disabled=locked)
                count = count_col.number_input("How many", min_value=0, max_value=plan_costs.MAX_COUNT, step=1,
                                               value=int(row["count"]), key=f"{prefix}count_{uid}",
                                               label_visibility=shown, disabled=locked)
                items.append({"name": name, "each": each, "count": count})
                with sum_col:
                    shell.html(f'<div class="ais-plan-linesum">{_whole(each * count)}</div>')
                drop_col.button("", icon=":material/close:", key=f"{prefix}drop_{uid}", type="tertiary",
                                help="Remove this item", on_click=_drop_item, args=(items_key, uid), disabled=locked)
        if not locked and len(rows) < plan_costs.MAX_ITEMS:
            with st.container(horizontal=True):
                st.button("Add item", icon=":material/add:", key=prefix + "add_item", on_click=_add_item,
                          args=(items_key, 1))
                if people:
                    st.button(f"Add one per person ({people})", icon=":material/group:", key=prefix + "add_each",
                              type="tertiary", on_click=_add_item, args=(items_key, people))
    return plan_costs.estimate(items, rough), plan_costs.clean_items(items)


def _editor(mode: str, ref: str | None) -> None:
    """One form for every field of a planned event, a suggestion, or a new event."""
    ctx = st.session_state.get("_event_plan_ctx") or {"rows": [], "by_key": {}}
    rec = ctx["by_key"].get(ref) if mode == "suggested" else None
    row = club = game = None
    if mode == "planned":
        wanted = outbox.real_id(int(ref))
        row = next((r for r in ctx["rows"] if outbox.real_id(int(r["planned_event_id"])) == wanted), None)
    if mode == "club" and not club_term.empty:
        match = club_term[club_term["event_id"].astype(int) == int(ref)]
        club = match.iloc[0].to_dict() if not match.empty else None
    if mode == "new" and str(ref or "").startswith("game:"):
        game = next((g for g in game_schedule.basketball_home_games(*window)
                     if g["date"].isoformat() == str(ref)[5:]), None)
    if (mode == "suggested" and rec is None) or (mode == "planned" and row is None) or (mode == "club" and club is None):
        shell.say("This event is no longer in the plan.", caption=True)
        return
    prefix = f"{DIALOG}{mode}_{_wk(str(ref))}_"
    if row is not None:
        start_day = pd.to_datetime(row.get("event_date"), errors="coerce")
        base = {"title": str(row["title"]), "day": start_day.date() if pd.notna(start_day) else None,
                "start": _text(row.get("start_time")), "end": _text(row.get("end_time")),
                "place": _text(row.get("location")), "people": int(row.get("expected_attendance") or 0),
                "cost": float(row.get("estimated_cost") or 0), "items": row.get("cost_items") or [],
                "note": _text(row.get("note"))}
    elif rec is not None:
        base = {"title": rec.title, "day": rec.event_date, "start": rec.start_time or "", "end": "",
                "place": rec.location or "", "people": int(rec.expected_attendance or 0),
                "cost": 0.0 if _no_cost(rec) else round(float(rec.estimated_cost), 2), "items": [], "note": ""}
    elif club is not None:
        base = {"title": str(club["title"])[:event_ideas.MAX_TITLE], "day": club["day"], "start": _text(club.get("start_time")),
                "end": _text(club.get("end_time")), "place": _text(club.get("location"))[:120],
                "people": int(club["attendance"]) if not _blank(club.get("attendance")) else 0,
                "cost": 0.0, "items": [], "note": ""}
    elif game is not None:
        rank = f"No. {game['rank']} " if game["rank"] else ""
        base = {"title": f"Basketball vs {game['opponent']}", "day": game["date"], "start": game["time"] or "", "end": "",
                "place": "O'Connell Center", "people": 0, "cost": 0.0, "items": [],
                "note": f"Home game against {rank}{game['opponent']}" + (f", on {game['tv']}" if game["tv"] else "")}
    else:
        idea = str(ref)[5:] if ref and str(ref).startswith("idea:") else ""
        pre = date.fromisoformat(ref) if ref and re.fullmatch(r"\d{4}-\d\d-\d\d", str(ref)) else None
        base = {"title": idea[:event_ideas.MAX_TITLE], "day": pre or max(window[0], min(TODAY, window[1])), "start": "",
                "end": "", "place": "", "people": 0, "cost": 0.0, "items": [], "note": ""}

    if rec is not None:
        shell.say(escape(rec.reason), caption=True)
    if club is not None or (row and plan_costs.club_event_id(row.get("suggestion_key"))):
        shell.say("Already on the club calendar. What you save here stays in your plan; the club calendar isn't changed.",
                  caption=True)
    locked = not can_edit
    name = st.text_input("Event name", value=base["title"], max_chars=event_ideas.MAX_TITLE, key=prefix + "title",
                         disabled=locked)
    if base["day"] is None:
        shell.say("This event has no date yet. Pick one.", caption=True)
    day_value = base["day"] if base["day"] and window[0] <= base["day"] <= window[1] else window[0]
    when, begins, ends = st.columns([2, 1, 1])
    day = when.date_input("Date", value=day_value, min_value=window[0], max_value=window[1], key=prefix + "day",
                          disabled=locked)
    begin = begins.time_input("Starts", value=_time_of(base["start"]), key=prefix + "start", step=900, disabled=locked)
    finish = ends.time_input("Ends", value=_time_of(base["end"]), key=prefix + "end", step=900, disabled=locked)
    place_col, people_col = st.columns([2, 1])
    place = place_col.text_input("Location", value=base["place"], max_chars=120, key=prefix + "place", disabled=locked)
    people = people_col.number_input("People expected", min_value=0, max_value=5000, step=5, value=base["people"],
                                     key=prefix + "people", disabled=locked)
    kind = (row.get("kind") if row else rec.kind if rec else None) or event_ideas.event_kind(name)[0]
    total, items = _cost_editor(prefix, base, kind, int(people), locked)
    note = st.text_input("Note", value=base["note"], max_chars=event_ideas.MAX_NOTE, key=prefix + "note", disabled=locked)
    shell.html(f'<div class="ais-plan-total"><span>{"Total of your items" if items else "Estimated cost"}</span>'
               f'<b>{format_currency(total)}</b></div>')
    if locked:
        return

    save_col, cancel_col, delete_col = st.columns([1.4, 1, 1.4])
    label = {"planned": "Save changes", "suggested": "Add to plan", "new": "Add to plan", "club": "Add to plan"}[mode]
    if cancel_col.button("Cancel", key=prefix + "cancel"):
        _forget_dialog()
        st.rerun()
    if save_col.button(label, type="primary", key=prefix + "save"):
        frame = pd.DataFrame([{
            "title": name, "event_date": day, "estimated_cost": total, "expected_attendance": int(people),
            "note": note, "kind": kind,
        }])
        cleaned, problems = event_ideas.clean_planned_events(frame, window, semester)
        if problems or not cleaned:
            for problem in dict.fromkeys(problems or ["Every event needs a name."]):
                shell.notify("warning", problem)
            return
        values = {**cleaned[0], "location": place.strip() or None, "cost_items": items,
                  "start_time": f"{begin:%H:%M}" if begin else None, "end_time": f"{finish:%H:%M}" if finish else None,
                  "fixed_cost": total, "per_head_cost": 0.0}
        if row is not None:
            values["planned_event_id"] = int(row["planned_event_id"])
        elif rec is not None:
            values = {**rec.as_planned_event(), **values}
        else:
            values["source"] = "manual"
            values["suggestion_key"] = plan_costs.club_key(int(ref)) if club is not None else ref if game is not None else None
        result, new_id = repo.save_planned_event(int(committee_id), semester, values, allowed, identity.email)
        if result.error:
            shell.notify("warning", result.error)
            return
        if row is not None:
            _set_undo("revert", f"edited {row['title']}", pid=int(row["planned_event_id"]),
                      fields={k: v for k, v in _row_snapshot(row).items() if k not in ("source", "suggestion_key", "kind")})
        else:
            edits = {rec.key: dict(st.session_state.get(EDITS, {}).get(rec.key, {}))} if rec is not None else {}
            _set_undo("added", f"added {cleaned[0]['title']}", pids=[new_id], edits=edits)
        if rec is not None:
            st.session_state.get(EDITS, {}).pop(rec.key, None)
        _forget_dialog()
        _say(f"{'Saved' if row is not None else 'Added'} {cleaned[0]['title']}.")
        st.rerun()
    if row is not None and delete_col.button("Delete event", key=prefix + "delete"):
        result = repo.delete_planned_event(int(row["planned_event_id"]), allowed, identity.email)
        if result.error:
            shell.notify("warning", result.error)
            return
        _set_undo("deleted", f"deleted {row['title']}", row=_row_snapshot(row))
        _forget_dialog()
        _say(f"Deleted {row['title']}. Undo last change brings it back.")
        st.rerun()


@st.dialog("Edit event" if can_edit else "Event", width="medium", on_dismiss=_forget_dialog)
def _dialog_planned(ref):
    _editor("planned", ref)


@st.dialog("Suggested event", width="medium", on_dismiss=_forget_dialog)
def _dialog_suggested(ref):
    _editor("suggested", ref)


@st.dialog("Add an event", width="medium", on_dismiss=_forget_dialog)
def _dialog_new(ref):
    _editor("new", ref)


@st.dialog("Add costs to this event" if can_edit else "Event", width="medium", on_dismiss=_forget_dialog)
def _dialog_club(ref):
    _editor("club", ref)


_DIALOGS = {"club": _dialog_club, "planned": _dialog_planned, "suggested": _dialog_suggested, "new": _dialog_new}


# --- The planner: one fragment ----------------------------------------------------------------


@st.fragment
def _planner() -> None:
    _sync()
    S.open_next = None   # what a button inside a card asked to open
    to_open = st.session_state.pop(OPEN_KEY, None)
    _top()

    shell.html('<span class="ais-plan-split" style="display:none"></span>')
    view = st.session_state.get(VIEW_KEY) or "calendar"
    shell.html(f'<span class="ais-plan-view" data-view="{escape(str(view))}" style="display:none"></span>')
    with st.container(key="event_plan_viewpick"):
        st.segmented_control(
            "Show", ["calendar", "suggestions"], default="calendar", key=VIEW_KEY, label_visibility="collapsed",
            format_func=lambda v: "Calendar" if v == "calendar" else f"Suggestions ({len(S.recs)})")

    calendar_column, suggestion_column = st.columns([3, 1.45], gap="medium")
    with calendar_column:
        with st.container(key="event_plan_main"):
            _tools()
            shell.html(cal.legend_markup(suggestions=bool(st.session_state.get(SHOW_KEY))))
            dated = [pd.to_datetime(r.get("event_date"), errors="coerce") for r in S.rows]
            first_days = [d.date() for d in dated if pd.notna(d)] + [r.event_date for r in S.recs] + (
                [] if club_term.empty else [d for d in club_term["day"] if d >= TODAY])
            start = min(first_days) if first_days else (TODAY if window[0] <= TODAY <= window[1] else window[0])
            event = cal.plan_calendar(
                start, _items(), key=f"event_plan_cal_{committee_id}_{semester}", editable=can_edit,
                min_month=window[0], max_month=window[1], today=TODAY,
                announce=st.session_state.pop(ANNOUNCE_KEY, ""),
            )
            injected = st.session_state.pop(INJECT_KEY, None)
            if injected:
                event = cal.parse_trigger(injected)
            if event is not None:
                to_open = _from_calendar(event) or to_open
            to_open = _plan_list() or to_open
    with suggestion_column:
        with st.container(key="event_plan_side"):
            _suggestions()

    to_open = S.open_next or to_open
    if to_open is not None:
        mode, ref = to_open
        _DIALOGS[mode](ref)


_planner()
