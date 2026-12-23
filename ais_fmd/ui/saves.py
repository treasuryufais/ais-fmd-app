"""
Tells a person when one of their background saves failed (data/outbox.py).

A quiet check every few seconds, on pages that save. When everything landed it
draws nothing. When something didn't, the page redraws (which puts the item
back where it was) and this says what failed and why, with one button to retry.
"""

from __future__ import annotations

from html import escape

import streamlit as st

from .. import auth
from ..data import outbox

CHECK_SECONDS = 4
_SEEN = "_saves_seen"


def _retry(op_id: int) -> None:
    outbox.retry(op_id)


def _dismiss(op_id: int) -> None:
    outbox.dismiss(op_id)


def failures() -> None:
    """Each failed save, in words, with Try again and Dismiss."""
    failed = outbox.failures(outbox.session_id())
    if not failed:
        return
    with st.container(key="ais_save_failures"):   # pinned to the window: the click may have been far down the page
        for op in failed:
            _notice(op)


def _notice(op) -> None:
    from . import shell

    with st.container(key=f"save_failed_{op.id}", horizontal=True, vertical_alignment="center"):
        shell.html(f'<div class="ais-save-failed" role="alert"><b>Didn\'t save: {escape(op.label)}.</b> '
                   f"It's back to how it was. {escape(op.error or '')}</div>")
        st.button("Try again", key=f"save_retry_{op.id}", type="primary", on_click=_retry, args=(op.id,))
        st.button("Dismiss", key=f"save_dismiss_{op.id}", type="tertiary", on_click=_dismiss, args=(op.id,))


@st.fragment(run_every=CHECK_SECONDS)
def _watch() -> None:
    failed = {op.id for op in outbox.failures(outbox.session_id())}
    new = failed - st.session_state.get(_SEEN, set())
    st.session_state[_SEEN] = failed
    if new:
        st.rerun(scope="app")
    failures()


def watch() -> None:
    if not outbox.enabled():
        return
    identity = st.session_state.get(auth.SESSION_KEY)
    if getattr(identity, "read_only", False):
        return
    _watch()
