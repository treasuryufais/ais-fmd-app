"""The note at the bottom of every page: which update is running and what it changed."""

from __future__ import annotations

import html

import pytest

import version


@pytest.mark.parametrize(("person", "address"), [("vp", "/committee"), ("vp", "/events/plan?as=sheet"), ("treasurer", "/"), ("member", "/dues")])
def test_every_page_says_which_update_is_running(visit, person, address):
    latest = version.UPDATES[0]
    page = html.unescape(visit(person).get(address).text)
    note = page.split('<details class="version">')[1].split("</details>")[0]
    assert f"Update #{latest.pr}</b>{latest.title}, {latest.day}" in note
    assert f'href="{version.REPO}/pull/{latest.pr}"' in note
    for change in latest.changes:
        assert change in note


def test_nobody_signed_out_is_shown_it(client):
    assert '<details class="version">' not in client.get("/login").text


def test_the_updates_are_newest_first_and_each_says_something():
    numbers = [u.pr for u in version.UPDATES]
    assert numbers == sorted(set(numbers), reverse=True)
    for update in version.UPDATES:
        assert update.title and update.changes and all(change.endswith(".") for change in update.changes)
        # VPs read this, so it says nothing of what only the treasurer sees.
        assert "buffer" not in " ".join((update.title, *update.changes)).lower()
