"""
Choose on every row, apply once.

A list of things to decide used to save each one the moment its button was
pressed, and the page moved under the reader every time. Now a row only records
a choice, and one dark bar at the bottom applies all of them together.
"""

from __future__ import annotations

from typing import Callable, Iterable

import streamlit as st

from . import inbox


def _clear(keys: tuple[str, ...]) -> None:
    for key in keys:
        st.session_state[key] = None


def _set_all(keys: tuple[str, ...], value: str) -> None:
    for key in keys:
        if st.session_state.get(key) is None:
            st.session_state[key] = value


def choose_rest(name: str, label: str, keys: Iterable[str], value: str, *, disabled: bool = False) -> None:
    """A shortcut that gives every undecided row the same answer. Nothing is saved until the bar."""
    keys = tuple(keys)
    if len(keys) > 1:
        st.button(label, key=f"choose_rest_{name}", type="tertiary", icon=":material/done_all:",
                  on_click=_set_all, args=(keys, value), disabled=disabled)


def save_bar(name: str, ready: int, waiting: int, noun: str, keys: Iterable[str], apply: Callable[[], None],
             *, disabled: bool = False) -> None:
    """`ready` decided rows, `waiting` ones missing a detail (a committee to move to). `apply` saves them all."""
    inbox.styles()
    with st.container(key=f"ais-savebar-{name}"):
        text, buttons = st.columns([3, 2], vertical_alignment="center")
        said = f"**{ready}** chosen, not saved yet." if ready else "Choose an answer on any row above."
        if waiting:
            said += f" {waiting} still {'needs' if waiting == 1 else 'need'} a detail."
        text.markdown(said)
        with buttons.container(horizontal=True, horizontal_alignment="right"):
            if ready or waiting:
                st.button("Clear", key=f"{name}_clear", type="tertiary", on_click=_clear, args=(tuple(keys),))
            pressed = st.button(f"Apply {ready} {noun}{'' if ready == 1 else 's'}" if ready else f"Apply {noun}s",
                                type="primary", key=f"{name}_apply", disabled=disabled or not ready)
    if pressed:
        apply()
