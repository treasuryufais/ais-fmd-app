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
  st.cache_data,      pass-through decorators. Nothing is cached here; web/data.py
  st.cache_resource   holds the site's own short-lived snapshot.

Everything else raises AttributeError. `settings._setting` treats that as "no
Streamlit secrets", which is right: the new site is configured by environment
variables only. Anything else that reaches for `st.` is a page helper that should
not be running here, and fails loudly.

At cutover, when the Streamlit files are deleted, the shared modules lose their
`import streamlit` and this file goes with them.
"""

from __future__ import annotations

import contextvars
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
    """`@st.cache_data` and `@st.cache_data(ttl=...)`: the function, unchanged."""

    def __call__(self, func=None, **_options):
        def keep(function):
            function.clear = lambda *args, **kwargs: None
            return function

        return keep(func) if callable(func) else keep

    @staticmethod
    def clear() -> None:
        return None


def _missing(name: str):
    raise AttributeError(
        f"st.{name} was used inside the new site, which does not run Streamlit. "
        "Only session_state, cache_data and cache_resource exist here (web/streamlit_standin.py)."
    )


MODULE = types.ModuleType("streamlit")
MODULE.__doc__ = __doc__
MODULE.session_state = _SessionState()
MODULE.cache_data = _Cache()
MODULE.cache_resource = _Cache()
MODULE.__getattr__ = _missing  # type: ignore[attr-defined]
MODULE.IS_STANDIN = True
