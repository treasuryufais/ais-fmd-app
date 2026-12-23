"""What has to be true before any page is served: no Streamlit, and never the live database."""

from __future__ import annotations

import asyncio
import sys

import pytest

import data
import identity as who
import streamlit_standin
from ais_fmd import auth, settings

from .conftest import PEOPLE


def test_streamlit_is_the_stand_in():
    import streamlit

    assert streamlit is streamlit_standin.MODULE
    assert not any(name.startswith("streamlit.") for name in sys.modules)


def test_settings_come_from_the_environment_only(monkeypatch):
    monkeypatch.delenv("AIS_FMD_LLM_MODEL", raising=False)
    assert settings._setting("AIS_FMD_LLM_MODEL", "fallback") == "fallback"
    assert settings.secret_section("supabase") == {}


def test_anything_else_from_streamlit_fails_loudly():
    import streamlit as st

    with pytest.raises(AttributeError, match="does not run Streamlit"):
        st.write("hello")


def test_cache_data_remembers_per_argument_and_hands_out_copies():
    import streamlit as st

    calls = []

    @st.cache_data(ttl=300, show_spinner=False)
    def load(version, name):
        calls.append((version, name))
        return {"rows": [name]}

    first = load(1, "a")
    first["rows"].append("changed by the caller")
    assert load(1, "a") == {"rows": ["a"]}      # the caller's change did not reach the cache
    assert load(1, "b") == {"rows": ["b"]}
    assert load(2, "a") == {"rows": ["a"]}      # a bumped version is a new read
    assert calls == [(1, "a"), (1, "b"), (2, "a")]
    load.clear()
    load(1, "a")
    assert len(calls) == 4


def test_cache_data_expires(monkeypatch):
    import streamlit as st

    calls = []

    @st.cache_data(ttl=60)
    def load():
        calls.append(1)
        return len(calls)

    clock = [1000.0]
    monkeypatch.setattr(streamlit_standin.time, "monotonic", lambda: clock[0])
    assert (load(), load()) == (1, 1)
    clock[0] += 61
    assert load() == 2


def test_cache_resource_shares_one_object():
    import streamlit as st

    @st.cache_resource
    def holder():
        return {"value": 0}

    holder()["value"] += 1
    assert holder()["value"] == 1


def test_a_write_makes_the_repository_read_again():
    from ais_fmd.data import repositories as repo

    before = repo.data_version()
    repo.invalidate()
    assert repo.data_version() == before + 1


def test_the_theme_follows_the_chart_being_drawn():
    from ais_fmd.ui import theme

    assert theme.tokens() is theme.LIGHT
    with streamlit_standin.drawing("dark"):
        assert theme.tokens() is theme.DARK
    assert theme.tokens() is theme.LIGHT


def test_shared_code_asking_who_is_signed_in_gets_the_person_making_the_request():
    from starlette.requests import Request

    async def ask(person: str):
        scope = {"type": "http", "method": "GET", "path": "/", "query_string": b"", "scheme": "http",
                 "headers": [(b"host", b"localhost")], "server": ("localhost", 80),
                 "session": {who.SESSION_SAMPLE: who.to_session(PEOPLE[person], "sample")}}
        await who.current(Request(scope))
        return auth.current_user()

    # Two requests at once must not see each other's identity.
    async def both():
        return await asyncio.gather(ask("vp"), ask("president"))

    vp, president = asyncio.run(both())
    assert (vp, president) == (PEOPLE["vp"], PEOPLE["president"])


def test_the_site_is_on_sample_data_here():
    assert data.SOURCE == "sample"


LIVE_URL = f"https://{settings.LIVE_SUPABASE_REF}.supabase.co"
STAGING_URL = f"https://{settings.STAGING_SUPABASE_REF}.supabase.co"
REFUSED = "live books are read by the production deployment only"


@pytest.fixture
def host(monkeypatch):
    """Set where the site thinks it is running: the host's own word, and Mason's."""
    def at(vercel_env=None, data_word=None, url=""):
        monkeypatch.setenv("AIS_FMD_ENV", "production")
        monkeypatch.setenv("SUPABASE_URL", url)
        for name, value in (("VERCEL_ENV", vercel_env), ("AIS_FMD_DATA", data_word)):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
    return at


@pytest.mark.parametrize("url", [
    LIVE_URL,
    "https://someotherproject.supabase.co",
    "",
    # A URL that mentions staging but is the live project is still refused.
    f"{LIVE_URL}/?{settings.STAGING_SUPABASE_REF}",
])
def test_the_guard_refuses_everything_but_staging_off_the_production_site(host, url):
    host(url=url)
    with pytest.raises(SystemExit, match=REFUSED):
        data._guard()


@pytest.mark.parametrize("vercel_env, data_word", [
    (None, "live"),            # a laptop with the word set
    ("preview", "live"),       # the staging site with the word set by mistake
    ("development", "live"),
    ("production", None),      # the production site before Mason has said so
    ("production", "staging"),
    ("production", ""),
])
def test_live_needs_the_hosts_word_and_masons(host, vercel_env, data_word):
    host(vercel_env, data_word, LIVE_URL)
    with pytest.raises(SystemExit, match=REFUSED):
        data._guard()


def test_the_production_site_reads_live_when_both_say_so(host):
    host("production", "live", LIVE_URL)
    assert data._guard() == "live"
    host(" Production ", " LIVE ", LIVE_URL)
    assert data._guard() == "live"


@pytest.mark.parametrize("url", ["https://someotherproject.supabase.co", "", f"{LIVE_URL}/?{settings.STAGING_SUPABASE_REF}"])
def test_the_production_site_still_refuses_a_url_that_is_not_plainly_live(host, url):
    host("production", "live", url)
    with pytest.raises(SystemExit, match=REFUSED):
        data._guard()


def test_the_word_live_does_not_turn_staging_into_live(host):
    """The answer comes from the database the site reads, never from the word alone."""
    host("production", "live", STAGING_URL)
    assert data._guard() == "staging"


def test_the_guard_accepts_staging(monkeypatch):
    monkeypatch.setenv("AIS_FMD_ENV", "production")
    monkeypatch.setenv("SUPABASE_URL", f"https://{settings.STAGING_SUPABASE_REF}.supabase.co")
    assert data._guard() == "staging"


def test_the_env_file_is_not_read_by_the_tests():
    import os

    assert os.environ["AIS_FMD_WEB_ENV_FILE"] == ""


def test_forgetting_the_data_also_empties_the_shared_loaders():
    # After "Reset & reseed", Home and Dues must not go on showing the old sample data.
    import data
    from ais_fmd.data import repositories as repo

    data.backend()
    before, held = repo.data_version(), repo.load_bundle()
    assert repo.load_bundle().transactions.equals(held.transactions)
    data.forget()
    assert repo.data_version() != before


@pytest.mark.parametrize("source, shown", [
    ("sample", "SAMPLE"),
    ("staging", "STAGING"),
    ("live", None),
])
def test_only_a_practice_site_wears_the_pill(visit, monkeypatch, source, shown):
    """The real books carry no label, so a label always means it is safe to try things."""
    client = visit("treasurer")
    monkeypatch.setattr(data, "SOURCE", source)
    monkeypatch.setattr(data, "read_ahead", lambda: None)
    page = client.get("/help").text
    assert ('class="envpill"' in page) is bool(shown)
    if shown:
        assert f"<b>{shown}</b>" in page
    assert "NEW SITE" not in page
