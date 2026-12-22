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


def test_cache_decorators_leave_the_function_alone():
    import streamlit as st

    @st.cache_data(ttl=300, show_spinner=False)
    def double(n):
        return n * 2

    @st.cache_resource
    def triple(n):
        return n * 3

    assert (double(2), triple(2)) == (4, 6)
    double.clear(), st.cache_data.clear()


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


@pytest.mark.parametrize("url", [
    f"https://{settings.LIVE_SUPABASE_REF}.supabase.co",
    "https://someotherproject.supabase.co",
    "",
    # A URL that mentions staging but is the live project is still refused.
    f"https://{settings.LIVE_SUPABASE_REF}.supabase.co/?{settings.STAGING_SUPABASE_REF}",
])
def test_the_guard_refuses_everything_but_staging(monkeypatch, url):
    monkeypatch.setenv("AIS_FMD_ENV", "production")
    monkeypatch.setenv("SUPABASE_URL", url)
    with pytest.raises(SystemExit, match="only reads sample data or FMD Staging"):
        data._guard()


def test_the_guard_accepts_staging(monkeypatch):
    monkeypatch.setenv("AIS_FMD_ENV", "production")
    monkeypatch.setenv("SUPABASE_URL", f"https://{settings.STAGING_SUPABASE_REF}.supabase.co")
    assert data._guard() == "staging"


def test_the_env_file_is_not_read_by_the_tests():
    import os

    assert os.environ["AIS_FMD_WEB_ENV_FILE"] == ""
