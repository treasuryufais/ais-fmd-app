"""
Phase 7: the design directions (`web/looks.py`, `routes/design.py`).

A direction is a stylesheet one browser asks for. These check that nobody gets one
without asking, that asking is safe, and that each direction's colours can be read.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

import pytest

import looks
from ais_fmd.ui import theme

from .conftest import PEOPLE

LOOKS = Path(__file__).resolve().parents[1] / "static" / "looks"
EVERYONE = list(PEOPLE)


def _choose(browser, look: str, to: str = "/design"):
    return browser.post("/design/look", data={"look": look, "to": to})


# --- Who sees what ---------------------------------------------------------------------------


@pytest.mark.parametrize("person", EVERYONE)
def test_everyone_signed_in_opens_the_directions(visit, person):
    answer = visit(person).get("/design")
    assert answer.status_code == 200
    text = html.unescape(answer.text)
    for look in looks.LOOKS.values():
        assert f">{look.name}</h2>" in text and look.thesis in text and look.risk in text
    assert "<title>Design directions · UF AIS Financial Management</title>" in text
    # Each direction, and today's look, is offered on the pages this person may open, and no others.
    offered = {"member": ["Home", "Transactions"], "vp": ["My Committee", "My Transactions", "Events > Plan"]}.get(
        person, ["Home", "Transactions", "Events > Plan"])
    assert re.findall(r">See ([^<]+)</button>", text) == offered * (len(looks.LOOKS) + 1)      # each direction, and today's look
    for to in re.findall(r'name="to" value="([^"]+)"', text):
        assert visit(person).get(to).status_code == 200


@pytest.mark.parametrize("person", EVERYONE)
def test_nobody_gets_a_direction_without_asking(visit, person):
    browser = visit(person)
    for page in ("/", "/transactions", "/design"):
        text = browser.get(page).text
        assert "data-look" not in text and "/static/looks/" not in text and "lookbar" not in text and "lookcharts" not in text
    assert 'href="/design"' not in browser.get("/").text          # and no page sends anyone there


@pytest.mark.parametrize("person", EVERYONE)
@pytest.mark.parametrize("look", list(looks.LOOKS))
def test_a_direction_asked_for_is_shown_to_whoever_asked(visit, person, look):
    browser = visit(person)
    answer = _choose(browser, look, "/design?from=test")
    assert answer.status_code == 303 and answer.headers["location"] == "/design?from=test"
    assert browser.cookies.get(looks.COOKIE) == look
    text = html.unescape(browser.get("/design?from=test").text)
    assert f'data-look="{look}"' in text and f'/static/looks/{look}.css?v=' in text and 'id="lookcharts"' in text
    assert looks.LOOKS[look].fonts in text and "showing now" in text
    # The bar at the foot says which is showing, and comes back to this very page.
    bar = re.search(r'<form class="lookbar".*?</form>', text, re.S).group(0)
    assert re.findall(r'value="(\w*)" aria-pressed="true"', bar) == [look]
    assert '<input type="hidden" name="to" value="/design?from=test">' in bar


@pytest.mark.parametrize("look", list(looks.LOOKS))
def test_a_direction_changes_how_a_page_looks_and_nothing_on_it(visit, look):
    browser = visit("treasurer")
    plain = browser.get("/transactions?semester=All").text
    _choose(browser, look)
    dressed = browser.get("/transactions?semester=All").text
    assert f'data-look="{look}"' in dressed and "data-look" not in plain
    main = lambda page: re.search(r'<main class="page" id="main">.*?</main>', page, re.S).group(0)  # noqa: E731
    assert main(dressed) == main(plain) and "<tbody" in main(plain)


def test_going_back_to_todays_look(visit):
    browser = visit("treasurer")
    _choose(browser, "gameday")
    assert 'data-look="gameday"' in browser.get("/").text
    answer = _choose(browser, "", "/")
    assert answer.status_code == 303 and answer.headers["location"] == "/"
    assert browser.cookies.get(looks.COOKIE) is None and "data-look" not in browser.get("/").text


@pytest.mark.parametrize("look", ["pebble", "Ledger", "ledger.css", "../fmd", "<script>"])
def test_a_direction_that_is_not_one_of_ours_shows_nothing(visit, look):
    browser = visit("vp")
    assert _choose(browser, look).status_code == 303 and browser.cookies.get(looks.COOKIE) is None
    browser.cookies.set(looks.COOKIE, look)                    # a cookie someone wrote by hand
    text = browser.get("/").text
    assert "data-look" not in text and "/static/looks/" not in text and "lookbar" not in text


@pytest.mark.parametrize("to", ["https://example.test/", "//example.test/", "/\\example.test", "javascript:alert(1)", ""])
def test_choosing_never_sends_the_browser_off_the_site(visit, to):
    answer = _choose(visit("member"), "ledger", to)
    assert answer.status_code == 303 and answer.headers["location"] == "/design"


def test_someone_not_signed_in_is_sent_to_sign_in(client, monkeypatch):
    import identity as who

    monkeypatch.setattr(who, "open_mode", lambda: False)
    assert client.get("/design").status_code in (303, 401, 403)
    answer = _choose(client, "ledger")
    assert answer.status_code in (303, 401, 403) and looks.COOKIE not in answer.headers.get("set-cookie", "")


def test_choosing_is_a_form_and_reads_or_writes_no_data(visit):
    browser = visit("treasurer")
    assert browser.get("/design/look").status_code == 405
    assert browser.get("/design/look?look=ledger").status_code == 405 and browser.cookies.get(looks.COOKIE) is None


# --- The directions themselves -----------------------------------------------------------------


def _tokens(look: str) -> dict[str, tuple[str, str]]:
    """A direction's colours by name: (light, dark)."""
    css = (LOOKS / f"{look}.css").read_text(encoding="utf-8")
    block = css.split(f'html:root[data-look="{look}"] {{', 1)[1].split("}", 1)[0]
    found = {name: (light, dark) for name, light, dark in re.findall(r"--([\w-]+): light-dark\((#[0-9A-Fa-f]{6}), (#[0-9A-Fa-f]{6})\)", block)}
    found |= {name: (both, both) for name, both in re.findall(r"--([\w-]+): (#[0-9A-Fa-f]{6});", block)}
    return found


def _contrast(one: str, other: str) -> float:
    def light(colour: str) -> float:
        parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    high, low = sorted((light(one), light(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("look", list(looks.LOOKS))
def test_each_direction_is_a_whole_stylesheet_served_from_this_site(visit, look):
    answer = visit("member").get(f"/static/looks/{look}.css")
    assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/css")
    tokens = _tokens(look)
    for role in ("canvas", "card", "subtle", "accent", "accent-dim", "accent-tint", "positive", "positive-tint", "warning",
                 "warning-tint", "ink", "ink-soft", "ink-mute", "grid", "edge", "on-ink"):
        assert role in tokens, f"{look} leaves --{role} to today's look"
    # Every rule is for this direction only: nothing in the file can reach a page that did not ask.
    rules = re.sub(r"/\*.*?\*/", "", answer.text, flags=re.S)
    for selector in re.findall(r"(?:^|})\s*([^{}@]+)\{", rules):
        for part in re.split(r",(?![^()]*\))", selector):          # the commas between selectors, not those inside :is()
            assert f'[data-look="{look}"]' in part, f"{part.strip()!r} is not kept to {look}"


@pytest.mark.parametrize("look", list(looks.LOOKS))
@pytest.mark.parametrize("mode", [0, 1], ids=["light", "dark"])
def test_each_directions_text_can_be_read(look, mode):
    tokens = _tokens(look)
    for text in ("ink", "ink-soft", "ink-mute", "accent-dim", "positive", "warning"):
        for ground in ("canvas", "card", "subtle"):
            ratio = _contrast(tokens[text][mode], tokens[ground][mode])
            assert ratio >= 4.5, f"{look}: --{text} on --{ground} is {ratio:.2f} to 1"
    # What sits on each direction's own colour.
    on_colour = {"ledger": [("#FFFFFF", "shell")], "statement": [("#FFFFFF", "action"), ("ink", "field"), ("ink-soft", "field")],
                 "gameday": [("#000000", "field")], "glass": [("#FFFFFF", "action")]}[look]
    for text, ground in on_colour:
        colour = text if text.startswith("#") else tokens[text][mode]
        assert _contrast(colour, tokens[ground][mode]) >= 4.5, f"{look}: {text} on --{ground}"


@pytest.mark.parametrize("look", list(looks.LOOKS))
def test_charts_are_drawn_in_the_directions_colours(look):
    swaps = looks.LOOKS[look].charts()
    tokens = _tokens(look)
    css = (LOOKS / f"{look}.css").read_text(encoding="utf-8")
    assert swaps["font"] == looks.LOOKS[look].font and re.search(r"--font: \"?" + re.escape(swaps["font"]) + r"\b", css)
    for mode, palette in (("light", theme.LIGHT), ("dark", theme.DARK)):
        old = {pair[0]: pair[1] for pair in swaps[mode]}
        # The colours swapped out are the shared theme's own, so a change there is noticed here.
        assert set(old) == {palette.INK, palette.INK_SOFT, palette.INK_MUTE, palette.GRID, palette.ACCENT, palette.ACCENT_DIM}
        side = 0 if mode == "light" else 1
        assert old[palette.INK] == tokens["ink"][side] and old[palette.GRID] == tokens["grid"][side]
        assert old[palette.INK_MUTE] == tokens["ink-mute"][side] and old[palette.ACCENT] == tokens["accent"][side]


def test_the_swatches_shown_are_the_stylesheets_own_colours():
    for look in looks.LOOKS.values():
        used = (LOOKS / f"{look.key}.css").read_text(encoding="utf-8").upper()
        for role, light, dark in look.swatches:
            assert light.upper() in used and dark.upper() in used, f"{look.name}: {role} {light} / {dark} is not in its stylesheet"


# --- Glass: what is read through a pane ----------------------------------------------------------


def _over(top: str, under: str, share: float) -> str:
    """`top` at `share` opacity laid over `under`."""
    return "#" + "".join(f"{round(int(top[i:i + 2], 16) * share + int(under[i:i + 2], 16) * (1 - share)):02X}" for i in (1, 3, 5))


@pytest.mark.parametrize("mode", [0, 1], ids=["light", "dark"])
def test_text_on_glass_can_be_read_over_the_wash(mode):
    """
    A pane is its own fill at some share, with the page showing through the rest. The
    worst it can have behind it is the wash at full strength, which no screen quite
    reaches. (The blur also deepens the colour behind a little; this does not model that.)
    """
    css = (LOOKS / "glass.css").read_text(encoding="utf-8")
    tokens = _tokens("glass")
    shares = {name: int(share) / 100 for name, share in re.findall(r"--(glass[\w-]*): color-mix\(in srgb, var\(--card\) (\d+)%, transparent\)", css)}
    assert set(shares) == {"glass", "glass-thick", "glass-thin"} and min(shares.values()) >= 0.3
    washes = [tokens["wash-blue"][mode], tokens["wash-orange"][mode]]
    grounds = {f"the {wash} wash": wash for wash in washes}
    for name, share in shares.items():
        for under in washes + [tokens["canvas"][mode]]:
            grounds[f"--{name} over {under}"] = _over(tokens["card"][mode], under, share)
    for text in ("ink", "ink-soft", "ink-mute", "accent-dim", "positive", "warning", "action-ink"):
        for where, ground in grounds.items():
            ratio = _contrast(tokens[text][mode], ground)
            assert ratio >= 4.5, f"glass: --{text} on {where} is {ratio:.2f} to 1"


def test_glass_is_solid_where_transparency_is_unwanted_or_cannot_be_drawn():
    css = re.sub(r"\s+", " ", re.sub(r"/\*.*?\*/", "", (LOOKS / "glass.css").read_text(encoding="utf-8"), flags=re.S))
    solid = "{ --glass: var(--card); --glass-thick: var(--card); --glass-thin: var(--subtle);"
    asked = '{ html:root[data-look="glass"]:not([data-glass="clear"]) '
    assert "@media (prefers-reduced-transparency: reduce) " + asked + solid + " --blur: none; }" in css
    assert '@supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) { html:root[data-look="glass"] ' + solid + " }" in css
    # Every blur is drawn through the one setting those two switch off.
    blurs = re.findall(r"(?<=[{;] )(?:-webkit-)?backdrop-filter: ([^;]+);", css)        # declarations, not the @supports test
    assert blurs and set(blurs) == {"var(--blur)", "none"}


def test_glass_follows_the_devices_setting_unless_this_browser_asks_otherwise(visit):
    """Less transparency is an accessibility setting. Only the person judging Glass can set it aside, and only for themself."""
    browser = visit("treasurer")
    _choose(browser, "glass")
    page = browser.get("/design").text
    assert 'data-look="glass"' in page and "data-glass" not in page and "Show the glass anyway" in page
    answer = browser.post("/design/look", data={"look": "glass", "to": "/design", "clear": "yes"})
    assert answer.status_code == 303 and browser.cookies.get(looks.CLEAR_COOKIE) == "clear"
    page = browser.get("/design").text
    assert 'data-look="glass" data-glass="clear"' in page and "Follow the device\'s setting" in html.unescape(page)
    # Switching direction from the bar leaves that choice alone; no other direction is touched by it.
    _choose(browser, "statement")
    assert "data-glass" not in browser.get("/").text and browser.cookies.get(looks.CLEAR_COOKIE) == "clear"
    _choose(browser, "glass")
    assert 'data-glass="clear"' in browser.get("/").text
    browser.post("/design/look", data={"look": "glass", "to": "/design", "clear": "no"})
    assert browser.cookies.get(looks.CLEAR_COOKIE) is None and "data-glass" not in browser.get("/").text
    # A cookie written by hand with anything else in it does nothing, and neither does one with no direction chosen.
    browser.cookies.set(looks.CLEAR_COOKIE, "yes")
    assert "data-glass" not in browser.get("/").text
    _choose(browser, "")
    browser.cookies.set(looks.CLEAR_COOKIE, "clear")
    assert "data-glass" not in browser.get("/").text
