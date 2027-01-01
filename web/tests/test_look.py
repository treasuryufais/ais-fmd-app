"""
The site's look (`static/fmd.css`, `DESIGN.md`): Glass.

Panes are frosted glass over a wash of colour, so these check the things a look made
of transparency can get wrong: that text can be read on every ground it can land on,
that the glass is solid wherever it is unwanted or cannot be drawn, and that the two
colours keep to their own jobs. Also that the preview the look was chosen from is gone.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import charts
import render
from ais_fmd.ui import theme

from .conftest import PEOPLE

CSS = (Path(__file__).resolve().parents[1] / "static" / "fmd.css").read_text(encoding="utf-8")
RULES = re.sub(r"\s+", " ", re.sub(r"/\*.*?\*/", "", CSS, flags=re.S))
EVERYONE = list(PEOPLE)
MODES = ("light", "dark")


def _landing(person: str) -> str:
    """A page this person may open: a VP is sent from Home to their committee."""
    return "/committee" if person == "vp" else "/"


def _block(opening: str) -> dict[str, str]:
    body = RULES.split(opening + " {", 1)[1].split("}", 1)[0]
    return {name: value.strip() for name, value in re.findall(r"--([\w-]+): ([^;]+);", body)}


def _tokens(mode: str) -> dict[str, str]:
    """Every colour by name for one appearance: dark names only what differs from light."""
    light = _block(":root")
    return light if mode == "light" else light | _block(':root[data-theme="dark"]')


def _contrast(one: str, other: str) -> float:
    def light(colour: str) -> float:
        parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    high, low = sorted((light(one), light(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _over(top: str, under: str, share: float) -> str:
    """`top` at `share` opacity laid over `under`."""
    return "#" + "".join(f"{round(int(top[i:i + 2], 16) * share + int(under[i:i + 2], 16) * (1 - share)):02X}" for i in (1, 3, 5))


# --- The colours -----------------------------------------------------------------------------


def test_dark_is_the_same_whether_the_device_or_the_person_chose_it():
    by_device = _block('@media (prefers-color-scheme: dark) { :root:not([data-theme="light"])')
    assert by_device == _block(':root[data-theme="dark"]') and len(by_device) > 20


@pytest.mark.parametrize("mode", MODES)
def test_text_can_be_read_on_a_solid_ground(mode):
    tokens = _tokens(mode)
    for text in ("ink", "ink-soft", "ink-mute", "attention-ink", "positive", "warning", "action-ink"):
        for ground in ("canvas", "card", "subtle"):
            ratio = _contrast(tokens[text], tokens[ground])
            assert ratio >= 4.5, f"--{text} on --{ground} is {ratio:.2f} to 1"
    assert _contrast("#FFFFFF", tokens["action"]) >= 4.5, "a primary button's label"
    for tint, text in (("attention-tint", "attention-ink"), ("positive-tint", "positive"), ("warning-tint", "warning"), ("action-tint", "ink")):
        assert _contrast(tokens[text], tokens[tint]) >= 4.5, f"--{text} on --{tint}"


@pytest.mark.parametrize("mode", MODES)
def test_text_on_glass_can_be_read_over_the_wash(mode):
    """
    A pane is its own fill at some share, with the page showing through the rest. The
    worst it can have behind it is the wash at full strength, which no screen quite
    reaches. (The blur also deepens the colour behind a little; this does not model that.)
    """
    tokens = _tokens(mode)
    shares = {name: int(share) / 100 for name, share in re.findall(r"--(glass[\w-]*): color-mix\(in srgb, var\(--card\) (\d+)%, transparent\)", RULES)}
    assert set(shares) == {"glass", "glass-thick", "glass-thin"} and min(shares.values()) >= 0.3
    washes = [tokens["wash-blue"], tokens["wash-orange"]]
    grounds = {f"the {wash} wash": wash for wash in washes}
    for name, share in shares.items():
        for under in washes + [tokens["canvas"]]:
            grounds[f"--{name} over {under}"] = _over(tokens["card"], under, share)
    for text in ("ink", "ink-soft", "ink-mute", "attention-ink", "positive", "warning", "action-ink"):
        for where, ground in grounds.items():
            ratio = _contrast(tokens[text], ground)
            assert ratio >= 4.5, f"--{text} on {where} is {ratio:.2f} to 1"


def test_blue_acts_and_orange_warns():
    """Two names, so a control can never pick up the warning colour by reaching for "the accent"."""
    assert "--accent" not in CSS, "name it --action (to press) or --attention (to look at)"
    assert ":focus-visible { outline: 2px solid var(--ring);" in RULES
    assert "--ring: var(--action-ink);" in RULES
    assert re.search(r"\.btn\.primary:not\(:disabled\), a\.btn\.primary \{ background: var\(--action\);", RULES)
    # Orange is left on the things that warn, and on one committee's colour in the calendars.
    orange = re.findall(r"([^{}]+)\{[^{}]*var\(--attention\)[^{}]*\}", RULES)
    assert orange and all(re.search(r"error|over|bad|\.c5", selector) for selector in orange), orange


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_the_focus_ring_shows_on_every_surface(mode):
    """The ring sits outside its control, on whatever is behind: 3 to 1 against all of it."""
    tokens = _tokens(mode)
    for ground in ("canvas", "card", "subtle", "wash-blue", "wash-orange", "action-tint"):
        ratio = _contrast(tokens["action-ink"], tokens[ground])
        assert ratio >= 3, f"the ring on --{ground} is {ratio:.2f} to 1"


def test_every_focus_ring_is_the_one_ring():
    rings = re.findall(r"([^{}]+)\{[^{}]*outline: [^;]*var\(--(\w[\w-]*)\)[^{}]*\}", RULES)
    focus = [(selector, token) for selector, token in rings if ":focus" in selector]
    assert len(focus) >= 5
    assert all(token == "ring" for _, token in focus), focus
    # Nothing takes the ring away without a row around it that shows it instead.
    bare = re.findall(r"([^{}]+)\{[^{}]*outline: (?:none|0)\b[^{}]*\}", RULES)
    assert sorted(selector.strip() for selector in bare) == [".cm-open", ".pc-chip .pc-open:focus-visible"], bare
    assert ".pc-chip:has(.pc-open:focus-visible) { outline: 2px solid var(--ring);" in RULES
    assert ".cm-charge:focus-within, .cm-event:focus-within, .cm-li:focus-within { outline: 2px solid var(--ring);" in RULES


def test_a_touch_screen_never_gets_a_field_small_enough_to_zoom_the_page():
    """Safari on an iPhone zooms in on a focused field under 16px and stays zoomed."""
    touch = re.search(r"@media \(pointer: coarse\) \{ ([^{}]+)\{ font-size: 16px !important; \}", RULES)
    assert touch, "every field is 16px on a touch screen"
    assert "select, textarea" in touch.group(1) and touch.group(1).startswith("input:not(")
    # And the fix is never to forbid zooming: a person who needs it larger can still pinch.
    base = (Path(__file__).resolve().parents[1] / "templates" / "base.html").read_text(encoding="utf-8")
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in base


@pytest.mark.parametrize("person", EVERYONE)
def test_the_phones_navigation_drops_words_only_where_they_are_said_another_way(visit, person):
    """On a phone the profile is its icon and a tab is its word. Each still has a name."""
    page = visit(person).get(_landing(person)).text
    summary = re.search(r"<summary aria-label=\"Profile menu, signed in as ([^\"]+)\">(.*?)</summary>", page, re.S)
    assert summary and f'<span class="role">{summary.group(1)}</span>' in summary.group(2)
    for link in re.findall(r"<a href=[^>]+>(<span class=\"icon\" aria-hidden=\"true\">[^<]+</span>)([^<]*)</a>", page.split("</nav>")[0]):
        assert link[1].strip(), "a tab with no word would be an icon alone on a desktop and nothing at all on a phone"
    phone = RULES[RULES.rindex("@media (max-width: 640px)"):]
    assert ".profile > summary .role, .profile > summary .chev { display: none; }" in phone
    assert ".pills a .icon { display: none; }" in phone and ".profile > summary { width: 44px;" in phone


def test_a_tab_that_runs_past_the_capsule_fades_and_is_never_cut_off_hard():
    base = (Path(__file__).resolve().parents[1] / "templates" / "base.html").read_text(encoding="utf-8")
    for edge in ("before", "after"):
        assert f".pills.more-{edge} {{ --fade-{edge}: 28px; }}" in RULES
        assert f'pills.classList.toggle("more-{edge}"' in base
    assert "mask-image: linear-gradient(to right, transparent 0, #000 var(--fade-before), #000 calc(100% - var(--fade-after)), transparent 100%)" in RULES


def test_tabs_that_do_not_fit_go_under_more(visit):
    """The bar is never a sideways scroll where scripts run; without them every tab is still a link in it."""
    page = visit("treasurer").get("/").text
    bar = page.split('<details class="profile">')[0]
    assert bar.index('aria-label="Main"') < bar.index('<details class="morenav" hidden>')
    assert '<nav class="menu" aria-label="More pages"></nav>' in bar              # empty as sent: the script fills it
    assert len(re.findall(r"<a href=", bar.split("</nav>")[0])) == 8              # the treasurer's eight tabs, all in the bar
    base = (Path(__file__).resolve().parents[1] / "templates" / "base.html").read_text(encoding="utf-8")
    assert 'if (tabs[i].hasAttribute("aria-current")) continue;' in base         # the page you are on stays in the bar
    assert "more.hidden = shown.every(Boolean);" in base and "document.fonts.ready.then(arrange)" in base
    assert 'document.querySelectorAll("details.profile, details.morenav")' in base   # one open at a time, Escape closes
    assert ".morenav .menulink { min-height: 44px;" in RULES and ".profile { position: relative; flex: none; margin-left: auto; }" in RULES
    phone = RULES[RULES.rindex("@media (max-width: 640px)"):]
    assert ".morenav .menu { left: 0; right: 0; top: 62px; width: auto; }" in phone


def test_nothing_to_press_is_under_the_least_a_pointer_can_hit():
    assert "summary { min-height: 24px; }" in RULES
    for selector in (".grid thead th a.sort", ".golink", ".linkbtn"):
        rule = re.search(re.escape(selector) + r" \{([^{}]*)\}", RULES)
        assert rule and "min-height: 24px" in rule.group(1), selector


# --- Glass, and where it must not be ---------------------------------------------------------


def test_glass_is_solid_where_transparency_is_unwanted_or_cannot_be_drawn():
    solid = "{ --glass: var(--card); --glass-thick: var(--card); --glass-thin: var(--subtle);"
    assert '@media (prefers-reduced-transparency: reduce) { :root:not([data-glass="clear"]) ' + solid + " --blur: none; }" in RULES
    assert "@supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) { :root " + solid + " }" in RULES
    # Every blur is drawn through the one setting those two switch off.
    blurs = re.findall(r"(?<=[{;] )(?:-webkit-)?backdrop-filter: ([^;]+);", RULES)        # declarations, not the @supports test
    assert blurs and set(blurs) == {"var(--blur)", "none"}


@pytest.mark.parametrize("person", EVERYONE)
def test_glass_follows_the_devices_setting_unless_this_browser_asks_otherwise(visit, person):
    """Less transparency is an accessibility setting. Only the person at the browser sets it aside, and only for themself."""
    browser = visit(person)
    page = browser.get(_landing(person)).text
    assert "data-glass" not in page.split("<head>")[0]
    assert 'action="/profile/transparency"' in page and 'name="glass" value="device" aria-pressed="true"' in page
    answer = browser.post("/profile/transparency", data={"glass": "clear"}, follow_redirects=False)
    assert answer.status_code == 303 and browser.cookies.get(render.GLASS_COOKIE) == "clear"
    page = browser.get(_landing(person)).text
    assert 'data-glass="clear"' in page.split("<head>")[0] and 'name="glass" value="clear" aria-pressed="true"' in page
    # Something that is neither answer changes nothing.
    browser.post("/profile/transparency", data={"glass": "sideways"})
    assert 'data-glass="clear"' in browser.get(_landing(person)).text.split("<head>")[0]
    browser.post("/profile/transparency", data={"glass": "device"})
    assert browser.cookies.get(render.GLASS_COOKIE) is None and "data-glass" not in browser.get(_landing(person)).text.split("<head>")[0]
    # Nor does a cookie written by hand with anything else in it.
    browser.cookies.set(render.GLASS_COOKIE, "yes")
    assert "data-glass" not in browser.get(_landing(person)).text.split("<head>")[0]


def test_the_transparency_choice_is_offered_only_where_the_device_asks_for_less():
    assert ".profile form.seeglass { display: none; }" in RULES
    assert "@media (prefers-reduced-transparency: reduce) { .profile form.seeglass { display: flex; } }" in RULES


def test_choosing_transparency_from_another_site_is_refused(client):
    answer = client.post("/profile/transparency", data={"glass": "clear"}, headers={"Origin": "https://evil.example"})
    assert answer.status_code == 403 and client.cookies.get(render.GLASS_COOKIE) is None


# --- Charts ----------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_charts_are_drawn_in_the_sites_ink(mode):
    """The figures are built from the shared theme, which the Streamlit app still uses. Here they take this site's colours."""
    tokens = _tokens(mode)
    names = {"INK": "ink", "INK_SOFT": "ink-soft", "INK_MUTE": "ink-mute", "GRID": "grid", "ACCENT_DIM": "attention-ink"}
    assert {role: tokens[names[role]] for role in names} == charts.SITE[mode]
    shared = theme.LIGHT if mode == "light" else theme.DARK
    assert shared.ACCENT == tokens["attention"], "orange is the one colour the two share"

    def figure(t):
        import plotly.graph_objects as go

        drawn = go.Figure(go.Scatter(x=[1, 2], y=[1, 2], line={"color": t.INK}, fillcolor=theme._rgba(t.INK_MUTE, 0.2)))
        drawn.update_layout(title={"text": "t", "font": {"color": t.INK_SOFT}}, xaxis={"gridcolor": t.GRID})
        return drawn

    text = charts.draw(figure)[mode]
    json.loads(text.replace("<\\/", "</"))
    for role, ours in charts.SITE[mode].items():
        old = getattr(shared, role)
        if old.upper() != ours.upper():
            assert old.lower() not in text.lower(), f"{role} is still the shared theme's {old}"
            assert f"rgba({charts._triple(old)}," not in text.replace(" ", "")
    assert charts.SITE[mode]["INK"] in text and f"rgba({charts._triple(charts.SITE[mode]['INK_MUTE'])}," in text.replace(" ", "")
    assert "Onest" not in text and charts.SITE_FONT in text


def test_no_chart_can_be_zoomed_by_a_drag_or_a_double_tap():
    """A thumb scrolling past the My Committee bars zoomed them until every bar ran the full width."""
    import plotly.graph_objects as go

    loose = lambda tokens: go.Figure(go.Bar(x=[3, 1], y=["a", "b"], orientation="h"))  # noqa: E731
    for mode in MODES:
        layout = json.loads(charts.draw(loose)[mode])["layout"]
        assert layout["dragmode"] is False
        assert layout["xaxis"]["fixedrange"] is True and layout["yaxis"]["fixedrange"] is True
    script = (Path(__file__).resolve().parents[1] / "static" / "charts.js").read_text(encoding="utf-8")
    assert "scrollZoom: false" in script and "doubleClick: false" in script


def test_one_colours_new_value_is_never_taken_for_anothers_old_one(monkeypatch):
    monkeypatch.setitem(charts.SITE, "light", {"INK": theme.LIGHT.INK_SOFT, "INK_SOFT": theme.LIGHT.INK})
    swapped = charts._in_site_colours(f'["{theme.LIGHT.INK}", "{theme.LIGHT.INK_SOFT}"]', "light")
    assert json.loads(swapped) == [theme.LIGHT.INK_SOFT, theme.LIGHT.INK]


# --- The page, and the preview it was chosen from --------------------------------------------


@pytest.mark.parametrize("person", EVERYONE)
def test_every_page_wears_the_one_stylesheet(visit, person):
    head = visit(person).get(_landing(person)).text.split("</head>")[0]
    assert re.findall(r'<link href="(/static/[^"?]+)', head) == ["/static/fmd.css"]
    assert "family=Inter" in head and "Onest" not in head and head.count('name="theme-color"') == 2


@pytest.mark.parametrize("person", EVERYONE)
def test_the_preview_of_four_directions_is_gone(visit, person):
    browser = visit(person)
    assert browser.get("/design").status_code == 404
    assert browser.post("/design/look", data={"look": "ledger", "to": "/"}).status_code == 404
    for name in ("ledger", "statement", "gameday", "glass"):
        assert browser.get(f"/static/looks/{name}.css").status_code == 404
    # A browser still carrying the preview's cookie gets the same page as everyone else.
    plain = browser.get(_landing(person)).text
    browser.cookies.set("fmd_look", "ledger")
    assert browser.get(_landing(person)).text == plain and "data-look" not in plain and "lookbar" not in plain


def test_every_bracket_in_the_stylesheet_is_closed():
    """One stray brace throws away the whole block after it, and the page still opens (2026-12-31: the phone's styles)."""
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), CSS, flags=re.S)
    depth = {"{": 0, "(": 0}
    for number, line in enumerate(text.split("\n"), 1):
        for mark in line:
            if mark in "{(":
                depth[mark] += 1
            elif mark in "})":
                depth["{" if mark == "}" else "("] -= 1
            assert min(depth.values()) >= 0, f"line {number} closes what was never opened"
            assert mark != "{" or depth["("] == 0, f"line {number} opens a block inside a bracket"
    assert not any(depth.values())
