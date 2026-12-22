"""
What `import streamlit` resolves to inside the new site.

Two shared modules import Streamlit at the top: `ais_fmd/auth.py` (roles, the
`Identity` shape, the Google profile lookup) and `ais_fmd/data/repositories.py`
(the write functions and their read-only guard). The new site needs both and does
not run Streamlit. Editing them would change the live app, so this stands in for
the few names they touch, and they are used unchanged (docs/web-rewrite.md:
"prefer adapters in web/ over edits to ais_fmd/").

What it provides:

  st.session_state    one dict per request. `identity.current` puts the signed-in
                      Identity in it under `auth.SESSION_KEY`, so shared code that
                      asks `auth.current_user()` gets the person making the request.
  st.cache_data       remembers a function's answer per set of arguments for `ttl`
                      seconds, and hands each caller its own copy, as Streamlit does.
                      The repository's loaders rely on both: one database read per
                      five minutes, and callers free to change what they are given.
  st.cache_resource   remembers one shared object for the life of the process (the
                      backend, the data-version counter that writes bump).
  st.context.theme    "light" or "dark", set by web/charts.py while it draws each
                      chart both ways, so `ui.theme.tokens()` returns the right
                      palette without knowing who asked.

Everything else raises AttributeError. `settings._setting` treats that as "no
Streamlit secrets", which is right: the new site is configured by environment
variables only. Anything else that reaches for `st.` is a page helper that should
not be running here, and fails loudly.

At cutover, when the Streamlit files are deleted, the shared modules lose their
`import streamlit` and this file goes with them.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import functools
import pickle
import threading
import time
import types

_state: contextvars.ContextVar[dict | None] = contextvars.ContextVar("fmd_session_state", default=None)


def start_request() -> dict:
    """A fresh, empty session_state for the request being handled."""
    fresh: dict = {}
    _state.set(fresh)
    return fresh


class _SessionState:
    """`st.session_state`, backed by the current request."""

    @staticmethod
    def _dict() -> dict:
        current = _state.get()
        return current if current is not None else start_request()

    def get(self, key, default=None):
        return self._dict().get(key, default)

    def pop(self, key, *default):
        return self._dict().pop(key, *default)

    def setdefault(self, key, default=None):
        return self._dict().setdefault(key, default)

    def __getitem__(self, key):
        return self._dict()[key]

    def __setitem__(self, key, value) -> None:
        self._dict()[key] = value

    def __delitem__(self, key) -> None:
        del self._dict()[key]

    def __contains__(self, key) -> bool:
        return key in self._dict()


class _Cache:
    """`@st.cache_data` / `@st.cache_resource`, bare or with options."""

    def __init__(self, *, copies: bool):
        self._copies = copies
        self._stores: list[dict] = []
        self._lock = threading.Lock()

    def __call__(self, func=None, *, ttl: float | None = None, **_options):
        def wrap(function):
            store: dict = {}
            self._stores.append(store)

            @functools.wraps(function)
            def cached(*args, **kwargs):
                key = _key(args, kwargs)
                now = time.monotonic()
                with self._lock:
                    hit = store.get(key)
                if hit is None or (ttl is not None and now - hit[0] > ttl):
                    # Computed outside the lock: two requests may both read the
                    # database once, which is harmless; neither blocks the other.
                    hit = (now, function(*args, **kwargs))
                    with self._lock:
                        store[key] = hit
                return copy.deepcopy(hit[1]) if self._copies else hit[1]

            cached.clear = store.clear
            return cached

        return wrap(func) if callable(func) else wrap

    def clear(self) -> None:
        for store in self._stores:
            store.clear()


def _key(args: tuple, kwargs: dict) -> object:
    try:
        return pickle.dumps((args, sorted(kwargs.items())))
    except Exception:  # noqa: BLE001 - an argument that cannot be pickled: fall back to how it prints
        return repr((args, sorted(kwargs.items())))


# --- st.context.theme ----------------------------------------------------------------

_theme: contextvars.ContextVar[str] = contextvars.ContextVar("fmd_theme", default="light")


@contextlib.contextmanager
def drawing(mode: str):
    """Within this block, `st.context.theme.type` is `mode` ("light" or "dark")."""
    token = _theme.set(mode)
    try:
        yield
    finally:
        _theme.reset(token)


class _Theme:
    @property
    def type(self) -> str:
        return _theme.get()


class _Context:
    theme = _Theme()


def _missing(name: str):
    raise AttributeError(
        f"st.{name} was used inside the new site, which does not run Streamlit. "
        "Only session_state, cache_data, cache_resource and context.theme exist here (web/streamlit_standin.py)."
    )


MODULE = types.ModuleType("streamlit")
MODULE.__doc__ = __doc__
MODULE.session_state = _SessionState()
MODULE.cache_data = _Cache(copies=True)
MODULE.cache_resource = _Cache(copies=False)
MODULE.context = _Context()
MODULE.__getattr__ = _missing  # type: ignore[attr-defined]
MODULE.IS_STANDIN = True
