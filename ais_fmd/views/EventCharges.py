"""
Charges -- every charge drawn around the events it paid for (2026-11-27).

A month at a time, week by week: the charges on the left, the club's events on
the right, a line between each charge and its event. This is where a VP
confirms the links the rules guessed, or says "not this event", without
opening events one by one (domain/charge_links.py makes the picture,
ui/charge_map.py draws it).

How sure a link is uses one set of words everywhere: Confirmed, Strong match,
Probable, Weak guess, Suggestion, Not on an event, No event needed. Each Strong match / Probable /
Weak guess box has its own "Confirm" button; a bulk confirm covers Strong and
Probable only and states the dollars it touches; weak guesses are always checked
one by one.

Reviewing is one charge at a time: "Start reviewing" opens the first one in the
dialog, and each answer (yes / not this event / a different event / no event
needed) brings up the next. "No event needed" is for spending no calendar event
will ever explain: general spending, an impromptu social, a payback. It saves a
label and a note, never the charge's category (events.NO_EVENT).

It also works from the event: clicking one lists the open charges that could
belong to it, best first, to tick and confirm together.

Who may do what, the same rules as the Events page:

  VP          sees only their committee's charges (their budget lines) and every
              club event, but money only on their own committee's events.
              Confirms their own charges' guessed links; says "Not this event"
              with a short reason, which removes the link and puts the charge in
              the treasurer's Needs-attention queue as a flag (the VP never
              changes the booking); links their own unlinked or still-guessed
              charges to their own committee's events.
  Treasurer   sees everything, and also moves a charge to another event, unlinks
              it (with an optional reason), and confirms any link.
  President   reads everything, changes nothing ("View only").

The page body is one fragment, so a confirm or a link redraws the map, the
dollar strip and the buttons without rerunning the whole app. The dialog is
defined once, at module level.
"""

from __future__ import annotations

import calendar
import inspect
import re
from datetime import date, datetime, timedelta
from html import escape
from types import SimpleNamespace

import pandas as pd
import streamlit as st
from streamlit.errors import StreamlitAPIException

from ais_fmd import auth
from ais_fmd.config import categories, vp_committees
from ais_fmd.data import repositories as repo
from ais_fmd.domain import charge_links as cl
from ais_fmd.domain import events as events_domain
from ais_fmd.ui import charge_map, shell

auth.require(auth.Role.MEMBER)
identity = auth.current_user()
scoped = identity.committee_scoped
read_only = identity.read_only
is_treasurer = identity.can_write
can_act = is_treasurer or (scoped and not read_only)
TODAY = date.today()

PICK_KEY = "charges_pick"          # a trigger to act on this run (tests set it; the map sets it for real clicks)
SELECTED_KEY = "charges_selected"  # the charge whose panel is open
EVENT_KEY = "charges_event"        # the event whose panel is open
EVENT_SAVED_KEY = "charges_event_saved"   # what the event panel just saved, said once at its top
DISPUTE_KEY = "charges_dispute"    # the charge whose "Not this event" step is open
UNLINK_KEY = "charges_unlink_step"  # the charge whose unlink-reason step is open
CLOSED_KEY = "charges_panel_closed"
BULK_KEY = "charges_bulk"          # waiting for "yes, confirm them"
UNDO_KEY = "charges_undo"          # the one reversible last change: {"tid", "event_id" (to go back to, or None to unlink), "text"}
FULL_RERUN_KEY = "_charges_full_rerun"
TOAST_KEY = "_charges_toast"
ANNOUNCE_KEY = "_charges_announce"  # said once to screen readers
FOCUS_KEY = "_charges_refocus"      # the charge to give focus back to after its dialog closed
LAST_KEY = "charges_last"           # the charge just settled in the dialog, to go back to: {"tid", "text"}
FINISHED_KEY = "charges_finished"   # the dialog just settled the last one
TABLE_KEY = "charges_table"
MONTH_KEY = "charges_month"

OTHER_EVENT_MODE = "Another event"   # beside cl.NO_EVENT_LABELS in the dialog's one row of choices

CTX = SimpleNamespace()   # this run's data, for the dialog (a module-level function) to read

if scoped and identity.committee_id is None:
    shell.page_header("Charges", "Charges next to the events they paid for.")
    shell.empty_state("No committee assigned to your account", " Ask the treasurer to add your email under Officer Access.")
    st.stop()
my_title = vp_committees.title_for(identity.committee_id) if scoped else ""
shell.page_header(
    "Charges",
    f"Match each {my_title} charge to its event, or mark it as needing none."
    if scoped else "Match each charge to its event, or mark it as needing none.",
)
if not can_act:
    shell.html(shell.pill("View only", "muted"))

# A VP's own budget lines: the only charges they see, and the only events they
# see money for. Everyone else sees all of it (None).
my_ids: set[int] | None = set(vp_committees.budget_ids_for(identity.committee_id)) if scoped else None
# What the backend lets this identity link (None = the treasurer); it checks every pair itself.
link_scope: tuple[int, ...] | None = None if is_treasurer else tuple(sorted(my_ids or ()))


# --- Small helpers -------------------------------------------------------------------

def _month_name(ym: tuple[int, int]) -> str:
    return f"{calendar.month_name[ym[1]]} {ym[0]}"


def _dow(day: date) -> str:
    return f"{day:%a} {day:%b} {day.day}"


def _event_money_ok(event_id: int | None) -> bool:
    """May this identity book a charge to this event (money visible to them)?"""
    lookup = CTX.event_lookup
    if event_id is None or event_id not in lookup.index:
        return False
    if not scoped:
        return True
    committee = pd.to_numeric(lookup.at[event_id, "committee_id"], errors="coerce")
    return pd.notna(committee) and int(committee) in my_ids


def _may_move(charge: cl.ChargeItem) -> bool:
    """Treasurer: any charge. VP: only a charge no one has confirmed (unlinked, suggested or guessed)."""
    return is_treasurer or (can_act and charge.state != cl.CONFIRMED)


def _event_name(event_id) -> str:
    lookup = CTX.event_lookup
    if event_id not in lookup.index:
        return str(event_id)
    row = lookup.loc[event_id]
    return f"{_dow(pd.to_datetime(row['event_date']).date())} · {row['title']}"


def _event_title(event_id) -> str:
    lookup = CTX.event_lookup
    return str(lookup.at[event_id, "title"]) if event_id in lookup.index else "that event"


def _link_choices(charge: cl.ChargeItem) -> list[int]:
    frame = CTX.event_frame
    lookup = CTX.event_lookup
    near = frame[(frame["_day"] >= charge.day - timedelta(days=30)) & (frame["_day"] <= charge.day + timedelta(days=30))]
    return sorted((int(e) for e in near["event_id"] if _event_money_ok(int(e)) and int(e) != charge.event_id),
                  key=lambda e: (abs((lookup.at[e, "_day"] - charge.day).days), e))


def _in_fragment_run() -> bool:
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        ctx = get_script_run_ctx()
        return bool(ctx and getattr(ctx, "fragment_ids_this_run", None))
    except Exception:  # noqa: BLE001
        return False


def _rerun_part() -> None:
    """Redraw just this fragment (the map area, or the open dialog) when one is rerunning; otherwise a full rerun."""
    if not _in_fragment_run():
        # A full run: finish the fragment, then rerun once it has returned (see the bottom of the page).
        st.session_state[FULL_RERUN_KEY] = True
        return
    try:
        st.rerun(scope="fragment")
    except StreamlitAPIException:
        st.rerun()


def _done(message: str, *, from_dialog: bool = False, refocus: int | None = None) -> None:
    """Close the loop: a toast, a spoken line, focus back on the charge. A dialog needs a full rerun to close."""
    from streamlit import runtime
    if from_dialog or (runtime.exists() and _in_fragment_run()):
        st.toast(message)
    else:
        st.session_state[TOAST_KEY] = message   # shown after the fragment returns (a toast inside one, in a full run, confuses the test runner)
    st.session_state[ANNOUNCE_KEY] = message
    if refocus is not None:
        st.session_state[FOCUS_KEY] = refocus
    if from_dialog:
        st.session_state[CLOSED_KEY] = st.session_state.get(SELECTED_KEY)
        st.session_state.pop(DISPUTE_KEY, None)
        st.session_state.pop(UNLINK_KEY, None)
        st.rerun()
    _rerun_part()


def _settled(charge: cl.ChargeItem, message: str) -> None:
    """
    A charge was answered in the dialog: bring up the next one in place. Opened
    from outside the queue (a confirmed charge being changed), it closes instead.
    """
    queue = CTX.queue
    if charge.id not in queue:
        _done(message, from_dialog=True, refocus=charge.id)
        return
    st.session_state.pop(DISPUTE_KEY, None)
    st.session_state.pop(UNLINK_KEY, None)
    st.session_state[ANNOUNCE_KEY] = message
    following = cl.next_to_review(queue, charge.id)
    if following is None:
        st.session_state[FINISHED_KEY] = True
        st.session_state.pop(LAST_KEY, None)
    else:
        st.session_state[SELECTED_KEY] = following
        st.session_state[LAST_KEY] = {"tid": charge.id, "text": message}
    _rerun_part()


def _supports_reason(func) -> bool:
    try:
        return "reason" in inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False


def _link(charge: cl.ChargeItem, event_id: int, *, from_dialog: bool = False) -> None:
    """Link `charge` to `event_id` as confirmed, if this identity may."""
    full = CTX.full
    if not can_act or charge.id not in full.charges:
        shell.notify("warning", "You can't change this link.")
        return
    if not _may_move(charge):
        shell.notify("warning", "That link is confirmed, so only the treasurer can move it. Say \"Not this event\" if it's wrong.")
        return
    if not _event_money_ok(event_id):
        shell.notify("warning", "You can only link charges to your own committee's events.")
        return
    result = repo.link_transactions_to_events([(charge.id, int(event_id))], identity.email, link_scope)
    if result.error or result.failed:
        shell.notify("warning", result.error or "That charge couldn't be linked.")
        return
    # One undo slot, only for what existing calls can reverse exactly.
    if charge.tier in (cl.T_NONE, cl.T_SUGGESTION):
        st.session_state[UNDO_KEY] = {"tid": charge.id, "event_id": None, "text": f"linking {charge.label} to {_event_title(event_id)}"}
    elif charge.tier == cl.T_CONFIRMED and charge.event_id is not None:
        st.session_state[UNDO_KEY] = {"tid": charge.id, "event_id": charge.event_id, "text": f"moving {charge.label} to {_event_title(event_id)}"}
    else:
        st.session_state.pop(UNDO_KEY, None)
    if from_dialog:
        _settled(charge, f"{charge.label} linked to {_event_title(int(event_id))}.")
        return
    _done(f"Linked {charge.label} to {_event_name(int(event_id))}.", refocus=charge.id)


def _confirm(ids: list[int], *, from_dialog: bool = False) -> None:
    full = CTX.full
    amount = sum(full.charges[i].amount for i in ids if i in full.charges)
    first = full.charges.get(ids[0]) if len(ids) == 1 else None
    count = cl.confirmed_cost_count(full, first.event_id) if first is not None else None
    result = repo.confirm_event_links(ids, None if is_treasurer else tuple(sorted(my_ids)), identity.email)
    if result.error:
        shell.notify("warning", result.error)
        return
    if result.failed:
        shell.notify("warning", f"{cl.plural(len(result.failed), 'charge')} weren't yours to confirm, so they were left alone."
                     if len(result.failed) != 1 else "That charge wasn't yours to confirm, so it was left alone.")
        return
    if first is not None:
        title = _event_title(first.event_id)
        message = ("Confirmed." if count is None else f"Confirmed. {title} now has {cl.plural(count, 'confirmed cost')}.")
    else:
        message = f"Confirmed {cl.plural(result.updated, 'link')} · ${amount:,.0f}."
    st.session_state.pop(UNDO_KEY, None)   # confirming can't be undone here; an older undo would now be misleading
    if from_dialog and first is not None:
        _settled(first, f"{first.label} confirmed for {title}.")
        return
    _done(message, from_dialog=from_dialog, refocus=first.id if first is not None else None)


def _history_lines(charge_id: int) -> list[str]:
    """What happened to this charge's link, from the repository's history when it has one."""
    loader = getattr(repo, "load_link_history", None)
    if loader is None:
        return []
    try:
        frame = loader(charge_id)
    except Exception:  # noqa: BLE001 - history is a nicety, never a reason to break the dialog
        return []
    if frame is None or getattr(frame, "empty", True):
        return []

    def pick(row: dict, names: tuple[str, ...]):
        for name in names:
            value = row.get(name)
            if value is not None and not pd.isna(value) and str(value).strip():
                return value
        return None

    lines = []
    # load_link_history is newest first; its text is old_value -> new_value
    # ("inferred" -> "confirmed: GBM (2026-11-05)", "unlinked: <reason>", "disputed").
    for row in frame.to_dict("records")[:5]:
        after, before = pick(row, ("new_value",)), pick(row, ("old_value",))
        if after:
            action = str(after)
        elif before:
            action = f"unlinked from {before}"
        else:
            action = str(pick(row, ("action", "event", "change", "kind")) or "Changed").replace("_", " ")
        who = pick(row, ("actor", "by", "changed_by", "user", "linked_by"))
        when = pd.to_datetime(pick(row, ("at", "changed_at", "created_at", "timestamp", "rejected_at")), errors="coerce")
        why = pick(row, ("reason", "note"))
        text = action[:1].upper() + action[1:]
        if who:
            text += f" by {who}"
        if not pd.isna(when):
            text += f" on {_dow(when.date())}"
        if why:
            text += f": {why}"
        lines.append(text)
    return lines


# --- The charge dialog ------------------------------------------------------------------

def _panel_closed() -> None:
    st.session_state.pop(LAST_KEY, None)
    st.session_state.pop(FINISHED_KEY, None)
    st.session_state[CLOSED_KEY] = st.session_state.get(SELECTED_KEY)
    st.session_state[FOCUS_KEY] = st.session_state.get(SELECTED_KEY)
    st.session_state.pop(DISPUTE_KEY, None)
    st.session_state.pop(UNLINK_KEY, None)


def _dispute_step(charge: cl.ChargeItem) -> None:
    """Step two inside the dialog (dialogs can't nest): the reason, then send."""
    if charge.event_id is None:
        shell.say("This charge isn't linked to an event any more.", caption=True)
        return
    shell.say(f"**Not this event: {escape(_event_name(charge.event_id))}.** The link is removed and this charge goes to "
              "the treasurer's review queue with your reason. Its category and amount aren't changed.", caption=True)
    note = st.text_area("Why isn't this charge for that event?", key=f"charges_dispute_note_{charge.id}", max_chars=500,
                        placeholder="For example: this was the Tuesday meeting snacks, not the mixer.")
    go, back, _ = st.columns([2.2, 1, 3])
    if go.button("Send to the treasurer", type="primary", key=f"charges_dispute_go_{charge.id}"):
        result = repo.dispute_event_link(charge.id, tuple(sorted(my_ids)), note, identity.email)
        if result.error:
            shell.notify("warning", result.error)
            return
        _settled(charge, f"{charge.label} sent to the treasurer.")
    if back.button("Back", key=f"charges_dispute_back_{charge.id}"):
        st.session_state.pop(DISPUTE_KEY, None)
        _rerun_part()


def _unlink_step(charge: cl.ChargeItem) -> None:
    """Treasurer's unlink, second step: an optional reason, then do it."""
    shell.say(f"Unlink **{escape(charge.label)}** from **{escape(_event_title(charge.event_id))}**? "
              "Its category and amount aren't changed.", caption=True)
    reason = st.text_input("Reason (optional)", key=f"charges_unlink_reason_{charge.id}", max_chars=300)
    go, back, _ = st.columns([1.2, 1, 4])
    if go.button("Unlink", type="primary", key=f"charges_unlink_go_{charge.id}", icon=":material/link_off:"):
        func = repo.unlink_transaction_from_event
        result = func(charge.id, identity.email, reason=reason.strip()) if reason.strip() and _supports_reason(func) \
            else func(charge.id, identity.email)
        if result.error:
            shell.notify("warning", result.error)
        else:
            st.session_state.pop(UNDO_KEY, None)
            _done("Unlinked.", from_dialog=True, refocus=charge.id)
    if back.button("Back", key=f"charges_unlink_back_{charge.id}"):
        st.session_state.pop(UNLINK_KEY, None)
        _rerun_part()


def _alternatives(charge: cl.ChargeItem, limit: int = 3) -> list[tuple[int, float]]:
    """Up to `limit` other events nearby, best first, never a pair that was disputed, only ones this viewer may book to."""
    if not can_act or not _may_move(charge):
        return []
    allowed = {int(e) for e in CTX.event_frame["event_id"] if _event_money_ok(int(e))}
    return cl.runner_ups(CTX.money, charge.id, CTX.all_events, CTX.committees, exclude_event=charge.event_id,
                         rejected=CTX.rejections, allowed_event_ids=allowed, limit=limit)


def _likely_events(charge: cl.ChargeItem, lead: str) -> bool:
    """The next-likeliest events, one click each."""
    likely = _alternatives(charge, 3 if charge.event_id is None else 2)
    if not likely:
        return False
    shell.html(f'<div class="ais-rv-lead">{lead}</div>')
    with st.container(key="charge_likely", gap="small"):
        for event_id, _ in likely:
            if st.button(f"**{_plain(_event_title(event_id))}** {_dow(CTX.event_lookup.at[event_id, '_day'])}",
                         key=f"charges_alt_{charge.id}_{event_id}", width="stretch"):
                _link(charge, event_id, from_dialog=True)
    return True


def _plain(text: str) -> str:
    """Text for a widget label, with nothing left for Markdown to interpret."""
    return re.sub(r"([\\`*_{}\[\]<>#$~|:])", r"\\\1", str(text))


def _file_step(charge: cl.ChargeItem, label: str) -> None:
    """No event needed: the kind of spending is chosen; a note if it helps, done."""
    note = st.text_input("Note" if label == cl.OTHER else "Note (optional)", value=charge.filed_note, max_chars=cl.NOTE_MAX,
                         key=f"charges_file_note_{charge.id}", placeholder="For example: paper goods for the semester")
    if st.button(f"Save as {label.lower()}", type="primary", key=f"charges_file_go_{charge.id}"):
        reason, problem = cl.no_event_reason(label, note)
        if problem:
            shell.notify("warning", problem)
            return
        result = repo.reject_event_match(charge.id, events_domain.NO_EVENT, identity.email, link_scope, reason)
        if result.error:
            shell.notify("warning", result.error)
            return
        st.session_state[UNDO_KEY] = {"tid": charge.id, "event_id": None, "filed": True,
                                      "text": f"{charge.label} saved as {label.lower()}"}
        _settled(charge, f"{charge.label} saved as {label.lower()}.")
    shell.say(f"It stays in {escape(charge.category)}. Only the label and note are saved.", caption=True)


def _other_event_step(charge: cl.ChargeItem) -> None:
    """Any other event within a month, likeliest first."""
    likely = [event_id for event_id, _ in _alternatives(charge)]
    choices = likely + [e for e in _link_choices(charge) if e not in likely]
    link_key = f"charges_link_{charge.id}"
    if st.session_state.get(link_key) not in choices:
        st.session_state.pop(link_key, None)
    target = st.selectbox("Event", choices, index=None, format_func=_event_name, key=link_key,
                          placeholder="Events within a month" + (" (your committee's)" if scoped else ""))
    if st.button("Link to this event", disabled=target is None, type="primary" if target is not None else "secondary",
                 key=f"charges_link_go_{charge.id}"):
        _link(charge, int(target), from_dialog=True)


def _not_this_event(charge: cl.ChargeItem) -> None:
    """Turn a guess down in one click. The charge stays open so the next-best match, or the other choices, can take over."""
    result = repo.reject_event_match(charge.id, int(charge.event_id), identity.email, link_scope)
    if result.error:
        shell.notify("warning", result.error)
        return
    st.session_state.pop(UNDO_KEY, None)
    _rerun_part()


_MATCH_LEAD = {cl.T_CONFIRMED: "Confirmed for", cl.T_STRONG: "Strong match", cl.T_PROBABLE: "Probable match",
               cl.T_WEAK: "Weak guess", cl.T_SUGGESTION: "Possible match"}


def _match_block(charge: cl.ChargeItem, event: cl.EventItem) -> None:
    """The event this charge points at, and the one or two answers to it."""
    committee = categories.committee_name(charge.committee_id) if charge.committee_id is not None else None
    why = (cl.plain_why(charge.reason, "the event", committee=None if scoped else committee, likely=charge.likely)
           if charge.reason else "")
    score = charge.match_score
    tip = f' title="match score {score:.2f}"' if score is not None and charge.tier != cl.T_CONFIRMED else ""
    with st.container(key="charge_match"):
        shell.html(f'<div class="ais-rv-match"><small{tip}>{_MATCH_LEAD[charge.tier]}</small><b>{escape(event.title)}</b>'
                   f'<span>{_dow(event.day)}{". " + escape(why) if why else ""}</span></div>')
        if not can_act:
            return
        yes, no, _ = st.columns([1.3, 1.4, 0.6])
        if charge.tier in cl.UNCONFIRMED_TIERS and yes.button(
                "Yes, confirm", type="primary", key=f"charges_confirm_{charge.id}", width="stretch"):
            _confirm([charge.id], from_dialog=True)
        if charge.state == cl.SUGGESTED and _event_money_ok(event.id) and yes.button(
                "Yes, confirm", type="primary", key=f"charges_accept_{charge.id}", width="stretch"):
            _link(charge, event.id, from_dialog=True)
        if charge.state == cl.CONFIRMED and is_treasurer and yes.button(
                "Unlink", key=f"charges_unlink_{charge.id}", width="stretch"):
            st.session_state[UNLINK_KEY] = charge.id
            _rerun_part()
        # A VP's "no" to a stored link goes to the treasurer with a reason; a suggestion, or the
        # treasurer's own "no" to a guess, is just turned down.
        if charge.state in (cl.INFERRED, cl.CONFIRMED) and scoped:
            if no.button("Not this event", key=f"charges_dispute_open_{charge.id}", width="stretch"):
                st.session_state[DISPUTE_KEY] = charge.id
                _rerun_part()
        elif charge.state in (cl.INFERRED, cl.SUGGESTED) and no.button(
                "Not this event", key=f"charges_notthis_{charge.id}", width="stretch"):
            _not_this_event(charge)


def _filed_block(charge: cl.ChargeItem) -> None:
    with st.container(key="charge_match"):
        shell.html(f'<div class="ais-rv-match"><small>No event needed</small><b>{escape(charge.filed_label or "")}</b>'
                   + (f"<span>{escape(charge.filed_note)}</span>" if charge.filed_note else "") + "</div>")
        if can_act and st.button("Put back in review", key=f"charges_unfile_{charge.id}"):
            result = repo.clear_event_rejection(charge.id, events_domain.NO_EVENT, identity.email, link_scope)
            if result.error:
                shell.notify("warning", result.error)
                return
            st.session_state.pop(UNDO_KEY, None)
            _rerun_part()


def _finished() -> None:
    """The queue is empty: say so, and offer the way out."""
    shell.html('<div class="ais-rv"><b>All done</b>'
               f'<span>Every charge in {escape(CTX.month_word)} is settled{"" if CTX.scope_label == "All committees" else " for " + escape(CTX.scope_label)}.</span></div>')
    if st.button("Close", type="primary", key="charges_finish"):
        _panel_closed()
        st.rerun()


def _panel(charge_id: int) -> None:
    """
    One charge, one question: which event was it for? Read top to bottom: the
    charge, the best match with yes / no, then one row of other answers.
    Answering moves straight on to the next charge without closing.
    """
    if CTX.version != repo.data_version():
        _refresh()   # something was saved since the page drew; the map behind redraws when the dialog closes
    if st.session_state.get(FINISHED_KEY):
        _finished()
        return
    charge = CTX.full.charges.get(st.session_state.get(SELECTED_KEY, charge_id))
    if charge is None:
        shell.say("This charge isn't in the month you're looking at.", caption=True)
        return
    queue = cl.review_queue(CTX.full) if can_act else []

    last = st.session_state.get(LAST_KEY)
    if last and last["tid"] != charge.id and last["tid"] in CTX.full.charges:
        with st.container(horizontal=True, vertical_alignment="center", key="charge_last"):
            shell.html(f'<div class="ais-rv-last">✓ {escape(last["text"])}</div>')
            if st.button("Go back", type="tertiary", key="charges_back"):
                st.session_state[SELECTED_KEY] = last["tid"]
                st.session_state.pop(LAST_KEY, None)
                _rerun_part()

    shell.html(f'<div class="ais-rv"><strong>{charge_map._money(charge.amount)}</strong><b>{escape(charge.label)}</b>'
               f'<span>{_dow(charge.day)}, {escape(charge.category)}</span></div>')
    if charge.rejected_event_id is not None:
        shell.say(f"Not {escape(_event_title(charge.rejected_event_id))}: sent to the treasurer "
                  f"{cl.age_text(charge.rejected_at, TODAY) or 'already'}.", caption=True)

    if st.session_state.get(DISPUTE_KEY) == charge.id and scoped and can_act:
        _dispute_step(charge)
        return
    if st.session_state.get(UNLINK_KEY) == charge.id and is_treasurer:
        _unlink_step(charge)
        return

    event = CTX.full.events.get(charge.event_id) if charge.event_id is not None else None
    if event is not None:
        _match_block(charge, event)
    elif charge.state == cl.FILED:
        _filed_block(charge)

    if can_act and _may_move(charge):
        offered = charge.state not in (cl.FILED, cl.CONFIRMED) and _likely_events(
            charge, "Or one of these" if event is not None else "Likely events")
        # With nothing to go on, open on its likeliest kind of spending; otherwise the choices wait to be asked for.
        nothing = charge.state == cl.UNLINKED and not offered
        mode = st.pills(
            "No event matched. What was it?" if nothing else "Something else?",
            [OTHER_EVENT_MODE, *cl.NO_EVENT_LABELS],
            default=cl.likely_label(charge.details) if nothing else None,
            key=f"charges_mode_{charge.id}")
        if mode == OTHER_EVENT_MODE:
            _other_event_step(charge)
        elif mode is not None:
            _file_step(charge, mode)
    elif scoped and can_act:
        shell.say("Only the treasurer can move a confirmed link. If it's wrong, choose \"Not this event\".", caption=True)
    elif not can_act:
        shell.say("View only: the treasurer and the committee's VP confirm links.", caption=True)

    with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center", key="charge_foot"):
        with st.popover("Details", type="tertiary"):
            st.caption("Bank text")
            st.code(charge.details or "(no bank text)", language=None, wrap_lines=True)
            history = _history_lines(charge.id)
            if history:
                st.caption("History")
                for line in history:
                    shell.say(escape(line))
        if charge.id in queue:
            left = len(queue)
            shell.html(f'<div class="ais-rv-count">{left} left in {escape(CTX.month_word)}</div>')
            following = cl.next_to_review(queue, charge.id)
            if following is not None and st.button("Skip", key="charges_skip"):
                st.session_state[SELECTED_KEY] = following
                st.session_state.pop(LAST_KEY, None)
                _rerun_part()


# Defined once, at module level (a dialog created inside a rerun can desync, streamlit#17011).
_charge_dialog = st.dialog("Which event was this for?", width="small", on_dismiss=_panel_closed)(_panel)


# --- The event dialog ---------------------------------------------------------------------

def _event_closed() -> None:
    st.session_state.pop(EVENT_KEY, None)
    st.session_state.pop(EVENT_SAVED_KEY, None)


def _save_event_charges(event_id: int, chosen: list[cl.ChargeItem]) -> None:
    """Confirm the guesses already stored for this event and link the rest, in one go."""
    guessed = [c.id for c in chosen if c.state == cl.INFERRED and c.event_id == event_id]
    fresh = [(c.id, event_id) for c in chosen if c.id not in guessed]
    results = []
    if guessed:
        results.append(repo.confirm_event_links(guessed, link_scope, identity.email))
    if fresh:
        results.append(repo.link_transactions_to_events(fresh, identity.email, link_scope))
    problem = next((r.error for r in results if r.error), None) or (
        "Some of those charges couldn't be linked." if any(r.failed for r in results) else None)
    if problem:
        shell.notify("warning", problem)
        return
    message = f"{cl.plural(len(chosen), 'charge')} confirmed for {_event_title(event_id)}."
    st.session_state.pop(UNDO_KEY, None)
    st.session_state[EVENT_SAVED_KEY] = st.session_state[ANNOUNCE_KEY] = message
    _rerun_part()


def _event_panel(event_id: int) -> None:
    """
    One event: what it has cost so far, and the open charges that could belong
    to it, best first. Tick, save, go to the next event, all without closing.
    """
    if CTX.version != repo.data_version():
        _refresh()
    event_id = st.session_state.get(EVENT_KEY, event_id)
    if event_id not in CTX.event_lookup.index:
        shell.say("This event is no longer on the calendar.", caption=True)
        return
    day = CTX.event_lookup.at[event_id, "_day"]
    near = cl.build(CTX.money, CTX.all_events, CTX.links, day - timedelta(days=21), day + timedelta(days=21),
                    committees=CTX.committees, money_ids=my_ids, rejections=CTX.rejections)
    event = near.events.get(event_id)
    visible = event is not None and event.money_visible
    settled = [c for c in near.charges.values() if c.event_id == event_id and c.state == cl.CONFIRMED]
    saved = st.session_state.pop(EVENT_SAVED_KEY, None)
    if saved:
        shell.html(f'<div class="ais-rv-last">✓ {escape(saved)}</div>')
    where = event.location if event is not None and event.location else ""
    shell.html(f'<div class="ais-rv"><b>{escape(_event_title(event_id))}</b>'
               f'<span>{_dow(day)}{", " + escape(where) if where else ""}</span></div>')

    if not visible:
        shell.say("Only this event's committee and the treasurer can see its charges.", caption=True)
    else:
        if settled:
            total = sum(c.amount for c in settled)
            rows = "".join(f"<li><span>{escape(c.label)}</span><b>{charge_map._money(c.amount)}</b></li>"
                           for c in sorted(settled, key=lambda c: (c.day, c.id)))
            shell.html(f'<div class="ais-rv-lead">Confirmed, {charge_map._money(total)}</div><ul class="ais-rv-list">{rows}</ul>')
        guessed = sorted((c for c in near.charges.values() if c.event_id == event_id and c.state == cl.INFERRED),
                         key=lambda c: (c.day, c.id))
        possible = cl.possible_charges(CTX.money, event_id, CTX.all_events, near, CTX.committees, rejected=CTX.rejections)
        offered = guessed + [near.charges[i] for i, _ in possible]
        may = can_act and _event_money_ok(event_id)
        if offered:
            shell.html('<div class="ais-rv-lead">Possible charges</div>')
            chosen = []
            with st.container(key="event_charges", gap="small"):
                for c in offered:
                    likely = c.event_id == event_id and (c.tier in (cl.T_STRONG, cl.T_PROBABLE)
                                                         or c.confidence_label in ("High", "Medium"))
                    if st.checkbox(f"**{_plain(charge_map._money(c.amount))}** {_plain(c.label)}, {_dow(c.day)}", value=likely,
                                   disabled=not may, key=f"charges_event_tick_{event_id}_{c.id}"):
                        chosen.append(c)
            if may and st.button(f"Confirm {cl.plural(len(chosen), 'charge')}" if chosen else "Confirm", type="primary",
                                 disabled=not chosen, key=f"charges_event_go_{event_id}"):
                _save_event_charges(event_id, chosen)
        else:
            shell.say("No open charges look like they belong to this event.", caption=True)

    order = [e.id for e in sorted(CTX.full.events.values(), key=lambda e: (e.day, e.id)) if e.money_visible]
    if event_id in order and order.index(event_id) + 1 < len(order):
        following = order[order.index(event_id) + 1]
        with st.container(horizontal=True, horizontal_alignment="right"):
            if st.button("Next event", key="charges_event_next", help=_event_name(following)):
                st.session_state[EVENT_KEY] = following
                _rerun_part()


_event_dialog = st.dialog("What did this event cost?", width="small", on_dismiss=_event_closed)(_event_panel)


# --- The committee table ---------------------------------------------------------------

def _table_pick() -> None:
    """A click on a committee row sets the committee filter (runs before the rerun, so the selectbox may be written)."""
    state = st.session_state.get(TABLE_KEY)
    rows = list(getattr(getattr(state, "selection", None), "rows", None) or [])
    names = st.session_state.get("_charges_table_names") or []
    if rows and rows[0] < len(names) and names[rows[0]] in (st.session_state.get("_charges_committee_options") or []):
        st.session_state["charges_committee"] = names[rows[0]]


# --- The review card ---------------------------------------------------------------------

def _review_card(full: cl.ViewModel, month_word: str) -> None:
    """How many charges are left and the button that starts on them; the month in dollars underneath."""
    done, queue = cl.progress(full), CTX.queue
    left = queue if can_act else [c.id for c in full.charges.values() if c.state in (cl.INFERRED, cl.SUGGESTED, cl.UNLINKED)]
    waiting = done["total"] - done["done"] - len(left)
    with shell.card("charges-review"):
        text, go = st.columns([3, 2], vertical_alignment="center")
        headline = f"{cl.plural(len(left), 'charge')} to review" if left else f"{month_word} is done"
        detail = f"{done['done']} of {done['total']} done in {month_word}"
        if left:
            detail += f". ${sum(full.charges[i].amount for i in left):,.0f} still to match"
        if waiting:
            detail += f". {waiting} waiting on the treasurer"
        with text:
            shell.html(f'<div class="ais-lead"><b>{headline}</b><span>{detail}.</span></div>')
        bulk = cl.bulk_ids(full, my_ids) if can_act else []
        summary = cl.bulk_summary(full, bulk)
        with go.container(horizontal=True, horizontal_alignment="right"):
            if bulk and st.button(f"Confirm {len(bulk)} likely", key="charges_bulk_ask",
                                  help=f"Confirm every strong and probable match at once: ${summary['total']:,.0f}. It asks first."):
                st.session_state[BULK_KEY] = True
            if queue and st.button("Start reviewing", type="primary", key="charges_review_go"):
                _event_closed()
                st.session_state[SELECTED_KEY] = queue[0]
                for key in (CLOSED_KEY, LAST_KEY, FINISHED_KEY):
                    st.session_state.pop(key, None)
        if st.session_state.get(BULK_KEY) and bulk:
            _bulk_step(full, bulk, summary, month_word)
        elif not bulk:
            st.session_state.pop(BULK_KEY, None)
        st.html(charge_map.money_strip(cl.money_picture(full), month_word))


def _bulk_step(full: cl.ViewModel, bulk: list[int], summary: dict, month_word: str) -> None:
    """Strong match + Probable only, never weak guesses; says what it touches before it does."""
    weak = cl.weak_ids(full, my_ids)
    by_committee = ", ".join(f"{name} {n} (${amt:,.0f})" for name, (n, amt) in summary["by_committee"].items())
    shell.notify("info", f"**Confirm {cl.plural(len(bulk), 'link')} worth ${summary['total']:,.0f} in {month_word}?** {by_committee}. "
                         + (f"{cl.plural(len(weak), 'weak guess', 'weak guesses')} left for you to check. " if weak else "")
                         + "Confirmed links count as what each event cost.")
    yes, no, _ = st.columns([1.2, 1, 4])
    if yes.button("Yes, confirm them", type="primary", key="charges_bulk_yes"):
        st.session_state.pop(BULK_KEY, None)
        _confirm(bulk)
    if no.button("Cancel", key="charges_bulk_no"):
        st.session_state.pop(BULK_KEY, None)
        _rerun_part()


# --- The page --------------------------------------------------------------------------

def _refresh() -> None:
    """Rebuild the month from what is stored now, into CTX (for the page, and for the dialog after a save)."""
    bundle = repo.load_bundle()
    all_events = repo.load_events()
    links = repo.load_event_links()
    committees = repo.load_committees()
    loader = getattr(repo, "load_link_rejections", None)
    try:
        rejections = loader() if loader is not None else None
    except Exception:  # noqa: BLE001 - rejections are an extra guard, not a requirement
        rejections = None

    money = bundle.transactions
    if scoped:
        money = money[pd.to_numeric(money["budget_category"], errors="coerce").isin(my_ids)]
    event_frame = all_events.copy()
    event_frame["_day"] = pd.to_datetime(event_frame["event_date"], errors="coerce").dt.date
    CTX.version = repo.data_version()
    CTX.all_events, CTX.event_frame, CTX.event_lookup = all_events, event_frame, event_frame.set_index("event_id")
    CTX.links, CTX.money, CTX.committees, CTX.rejections = links, money, committees, rejections
    if getattr(CTX, "span", None) is not None:
        _build()


def _build() -> None:
    start, end = CTX.span
    CTX.full = cl.build(CTX.money, CTX.all_events, CTX.links, start, end, committees=CTX.committees,
                        scope_ids=CTX.scope_ids, money_ids=my_ids, rejections=CTX.rejections)
    CTX.queue = cl.review_queue(CTX.full) if can_act else []


@st.fragment
def _charges_area() -> None:
    all_events = repo.load_events()
    if all_events.empty:
        shell.empty_state("No events yet", " Sync the event schedule on the Events page, then come back to match charges to events.")
        return
    CTX.span = None
    _refresh()
    money = CTX.money

    # --- Controls
    months = cl.months_with_data(money, all_events)
    if (TODAY.year, TODAY.month) not in months:
        months.append((TODAY.year, TODAY.month))
        months.sort()
    if st.session_state.get(MONTH_KEY) not in months:
        st.session_state[MONTH_KEY] = cl.default_month(money, all_events, TODAY)

    def _step(delta: int) -> None:
        index = months.index(st.session_state[MONTH_KEY]) + delta
        st.session_state[MONTH_KEY] = months[max(0, min(index, len(months) - 1))]

    month_column, prev_column, next_column, scope_column, filter_column = st.columns(
        [2, 0.42, 0.42, 2.2, 3], vertical_alignment="bottom")
    at = months.index(st.session_state[MONTH_KEY])
    prev_column.button("", icon=":material/chevron_left:", on_click=_step, args=(-1,), disabled=at == 0,
                       key="charges_prev", help="Previous month")
    with month_column:
        year, month = st.selectbox("Month", months, format_func=_month_name, key=MONTH_KEY)
    next_column.button("", icon=":material/chevron_right:", on_click=_step, args=(1,), disabled=at == len(months) - 1,
                       key="charges_next", help="Next month")

    all_committees = False
    with scope_column:
        if scoped:
            st.text_input("Committee", value=my_title, disabled=True, key="charges_committee_fixed")
            scope_ids = my_ids
            scope_label = my_title
        else:
            present = sorted({categories.current_committee_id(c) for c in pd.to_numeric(money["budget_category"], errors="coerce").dropna()}
                             - {None}, key=lambda c: categories.committee_name(c))
            options = ["All committees", *[categories.committee_name(c) for c in present]]
            st.session_state["_charges_committee_options"] = options
            choice = st.selectbox("Committee", options, key="charges_committee")
            if choice == "All committees":
                scope_ids, scope_label, all_committees = None, "All committees", True
            else:
                wanted = next(c for c in present if categories.committee_name(c) == choice)
                scope_label = choice
                # The committee's own line plus any retired line that folds into it.
                scope_ids = {wanted} | {line for line, (owner, _) in categories.RETIRED_LINES.items() if owner == wanted}

    FILTERS = {"Needs review": cl.FILTER_REVIEW, "Done": cl.FILTER_CONFIRMED, "All": cl.FILTER_ALL}
    with filter_column:
        shown_label = st.segmented_control("Show", list(FILTERS), default="Needs review", key="charges_filter") or "Needs review"

    month_word = calendar.month_name[month]
    CTX.span, CTX.scope_ids, CTX.month_word, CTX.scope_label = cl.month_range(year, month), scope_ids, month_word, scope_label
    _build()
    full = CTX.full
    model = CTX.model = cl.filtered(full, FILTERS[shown_label])

    # Every part below has a fixed place, filled or not. Without that, a line appearing above
    # the map ("Undo last change") moves the map to a new slot, the browser rebuilds it, and the
    # page loses its scroll position on every save.
    review_place, undo_place, map_place, table_place = (st.container() for _ in range(4))

    # --- What to do now: the one loud thing on the page
    if full.charges:
        with review_place:
            _review_card(full, month_word)

    if all_committees and full.charges:
        with table_place, st.expander("By committee"):
            rows = cl.committee_table(full, TODAY)
            table = pd.DataFrame({
                "Committee": [r["name"] for r in rows],
                "To review": [r["review"] for r in rows],
                "Confirmed": [r["confirmed"] for r in rows],
                "Not yet confirmed": [r["unconfirmed"] for r in rows],
                "Oldest unconfirmed": ["" if r["oldest"] is None else cl.plural(r["oldest"], "day") for r in rows],
            })
            st.session_state["_charges_table_names"] = list(table["Committee"])
            st.dataframe(
                table, hide_index=True, width="stretch", key=TABLE_KEY, on_select=_table_pick, selection_mode="single-row",
                column_config={"Confirmed": st.column_config.NumberColumn(format="$%d"),
                               "Not yet confirmed": st.column_config.NumberColumn(format="$%d"),
                               "To review": st.column_config.NumberColumn(help="Charges nobody has settled yet, including suggestions and charges on no event")},
            )
            st.caption("Click a committee to see only its charges.")

    # --- Who may do what
    draggable = {c.id for c in model.charges.values() if can_act and _may_move(c)}
    droppable = {e.id for e in model.events.values() if can_act and _event_money_ok(e.id)}
    confirmable = {c.id for c in model.charges.values()
                   if can_act and (c.tier in cl.UNCONFIRMED_TIERS or (c.state == cl.SUGGESTED and _event_money_ok(c.event_id))) and (my_ids is None or (c.committee_id is not None and c.committee_id in my_ids))}
    notes = {c.id: f"Not {_event_title(c.rejected_event_id)}: sent to the treasurer "
                   f"{cl.age_text(c.rejected_at, TODAY) or 'already'}"
             for c in model.charges.values() if c.rejected_event_id is not None}
    notes.update({c.id: c.filed_note for c in model.charges.values() if c.filed_note})

    # Test hook / non-JS path: a trigger left in session state is handled like a click.
    selected: int | None = st.session_state.get(SELECTED_KEY)
    queued = charge_map.parse_trigger(st.session_state.pop(PICK_KEY, None))

    def _handle(trigger: tuple[str, int, int | None], *, rerun: bool) -> None:
        nonlocal selected
        kind, first, second = trigger
        if kind == "select":
            selected = first
            _event_closed()
            st.session_state[SELECTED_KEY] = first
            for key in (CLOSED_KEY, LAST_KEY, FINISHED_KEY):
                st.session_state.pop(key, None)
        elif kind == "confirm":
            charge = full.charges.get(first)
            if charge is not None and can_act and charge.tier in cl.UNCONFIRMED_TIERS:
                _confirm([first])
            elif charge is not None and can_act and charge.state == cl.SUGGESTED:
                _link(charge, charge.event_id)
            return
        elif kind == "confirmweek":
            try:
                monday = datetime.strptime(str(first), "%Y%m%d").date()
            except ValueError:
                return
            week = next((w for w in full.weeks if w.start == monday), None)
            ids = cl.week_strong_ids(full, week, my_ids) if week is not None and can_act else []
            if ids:
                _confirm(ids)
            return
        elif kind == "event":
            if first in full.events:
                st.session_state[EVENT_KEY] = first
                st.session_state.pop(SELECTED_KEY, None)
                selected = None
        elif kind == "drop":
            charge = full.charges.get(first)
            if charge is None or second not in full.events:
                return
            # Already there -- unless it is only suggested, when dropping it on that event accepts it.
            if charge.event_id == second and charge.state != cl.SUGGESTED:
                return
            _link(charge, second)
            return
        if rerun:
            _rerun_part()

    if queued:
        _handle(queued, rerun=False)

    # --- Undo (one slot)
    undo = st.session_state.get(UNDO_KEY)
    if can_act and undo and undo.get("tid") in full.charges:
        text_col, undo_col = undo_place.columns([5, 1.6], vertical_alignment="center")
        text_col.caption(f"Last change: {undo['text']}.")
        if undo_col.button("Undo last change", key="charges_undo_go", icon=":material/undo:"):
            if undo.get("filed"):
                result = repo.clear_event_rejection(undo["tid"], events_domain.NO_EVENT, identity.email, link_scope)
            elif undo["event_id"] is None:
                result = repo.unlink_transaction_from_event(undo["tid"], identity.email)
            else:
                result = repo.link_transactions_to_events([(undo["tid"], undo["event_id"])], identity.email, link_scope)
            st.session_state.pop(UNDO_KEY, None)
            if result.error or getattr(result, "failed", None):
                shell.notify("warning", result.error or "That couldn't be undone.")
            else:
                _done("Undone.", refocus=undo["tid"])

    # --- The map
    dialog_open = selected is not None and selected in full.charges and st.session_state.get(CLOSED_KEY) != selected
    if not full.charges and not full.events:
        with map_place:
            shell.empty_state("Nothing in " + month_word, " No charges or events fall in this month.")
    else:
        with map_place:
            clicked = charge_map.render(
                model, key=f"charges_map_{year}_{month}", selected=selected, draggable=draggable, droppable=droppable,
                confirmable=confirmable, notes=notes, dim_others=dialog_open,
                announce=st.session_state.pop(ANNOUNCE_KEY, None), focus=st.session_state.pop(FOCUS_KEY, None))
        if clicked:
            _handle(clicked, rerun=True)

    # --- The selected charge: a dialog over the map
    shown = full.charges.get(selected) if selected is not None else None
    if st.session_state.get(FULL_RERUN_KEY):
        return   # a full rerun is already queued; don't open a dialog we are about to redraw
    if st.session_state.get(EVENT_KEY) in full.events:
        _event_dialog(st.session_state[EVENT_KEY])
    elif shown is None:
        shell.say("Click a charge to see its likely events, or an event to see its possible charges." if can_act else
                  "Click a charge to see why it was matched. You have view-only access.", caption=True)
    elif st.session_state.get(CLOSED_KEY) != selected:
        _charge_dialog(selected)


_charges_area()
if st.session_state.get(TOAST_KEY):
    _late = st.session_state.pop(TOAST_KEY)
    from streamlit import runtime as _rt
    if _rt.exists():   # (the headless test runner can't place a toast made outside the fragment)
        st.toast(_late)
if st.session_state.pop(FULL_RERUN_KEY, None):
    st.rerun()
