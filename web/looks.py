"""
Phase 7: the design directions to choose between.

Nothing here changes how the site looks. A direction is one stylesheet laid over
`static/fmd.css`, for one browser, after that browser asks for it on `/design`
(a cookie, like Appearance). So each direction can be judged on the real pages,
with the real data and every state those pages have, and the site everyone else
sees stays as it is until one is picked.

A direction is CSS only: no template or route differs between them. Charts are
drawn from the shared theme's colours (`ais_fmd/ui/theme.py`), which this must not
edit, so a direction lists which of those colours to swap for its own and
`static/charts.js` swaps them as it draws. Once a direction is picked that becomes
a proper palette in `web/`, and the other stylesheets are deleted.

Glass was added after the first three, when Mason had picked Statement and asked to see
one after Apple's glass beside it.
"""

from __future__ import annotations

from dataclasses import dataclass

COOKIE = "fmd_look"
# Glass is solid on a device that asks for less transparency. Whoever is judging it there may ask to see it anyway.
CLEAR_COOKIE = "fmd_glass"

# The shared theme's colours a chart is drawn in (light, dark), by role.
_PEBBLE = {
    "ink": ("#111111", "#F2F2EF"),
    "ink_soft": ("#55565A", "#B9BAB6"),
    "ink_mute": ("#6B6C70", "#8C8D90"),
    "grid": ("#ECECE9", "#333331"),
    "accent": ("#D6400E", "#F0552A"),
    "accent_dim": ("#A8320B", "#FF9A74"),
}


@dataclass(frozen=True)
class Look:
    key: str
    name: str
    kind: str                         # which family of design it belongs to
    thesis: str                       # the one idea it owns
    refuses: str                      # the obvious choice it turns down
    type: str                         # the typeface, in words
    font: str                         # the family's CSS name, for charts
    fonts: str                        # where the browser fetches it
    swatches: tuple[tuple[str, str, str], ...]     # (role, light, dark)
    signature: str
    risk: str
    palette: dict[str, tuple[str, str]]            # chart roles: (light, dark)

    def charts(self) -> dict:
        """What `static/charts.js` swaps in a figure: [from, to] pairs for each appearance, and the font."""
        swaps = {"light": [], "dark": []}
        for role, (light, dark) in self.palette.items():
            swaps["light"].append([_PEBBLE[role][0], light])
            swaps["dark"].append([_PEBBLE[role][1], dark])
        return {"font": self.font, **swaps}


LOOKS: dict[str, Look] = {look.key: look for look in (
    Look(
        key="ledger", name="Ledger", kind="Pro instrument",
        thesis="The treasurer's book: ruled, dense and exact. Tables lead and the boxes around things go.",
        refuses="A grey screen of rounded cards with one accent colour.",
        type="Public Sans, one family, at 14px with tabular figures",
        font="Public Sans",
        fonts="https://fonts.googleapis.com/css2?family=Public+Sans:wght@400;500;600;700&display=swap",
        swatches=(("Shell", "#0021A5", "#0B1A66"), ("Paper", "#F4F5F7", "#0E1220"), ("Ink", "#0F1730", "#E8EBF4"),
                  ("Action", "#D6400E", "#F0552A"), ("Rule", "#DCE0E8", "#2A3350")),
        signature="The accountant's double rule under every total, and a calendar ruled like a ledger page.",
        risk="The plainest of them. It gives up warmth for room: about a third more rows fit on a screen.",
        palette={"ink": ("#0F1730", "#E8EBF4"), "ink_soft": ("#4A5368", "#AEB6CC"), "ink_mute": ("#5C667F", "#8590AB"),
                 "grid": ("#DCE0E8", "#2A3350"), "accent": ("#D6400E", "#F0552A"), "accent_dim": ("#A8320B", "#FF9A74")},
    ),
    Look(
        key="statement", name="Statement", kind="Fintech clarity",
        thesis="A bank statement you would want to read: calm, a lot of air, and large light figures.",
        refuses="The generic blue bank, and a strip of statistics with an icon over each.",
        type="Figtree, light weights for headings and figures, regular for reading",
        font="Figtree",
        fonts="https://fonts.googleapis.com/css2?family=Figtree:wght@300;400;500;600;700&display=swap",
        swatches=(("Field", "#DCE4FF", "#131C45"), ("Paper", "#EEF1F7", "#0B1020"), ("Ink", "#0A1A3F", "#EDF0FA"),
                  ("Action", "#0021A5", "#4D68F0"), ("Attention", "#D6400E", "#F0552A")),
        signature="Blue acts and orange warns: the two school colours never do each other's job. "
                  "One pale blue field behind each page's heading, with the first cards resting on its edge.",
        risk="The closest to today's look, and the least dense. Light type needs a good screen.",
        palette={"ink": ("#0A1A3F", "#EDF0FA"), "ink_soft": ("#46527A", "#B3BCDA"), "ink_mute": ("#5C678F", "#8A94B8"),
                 "grid": ("#E1E6F0", "#262F52"), "accent": ("#D6400E", "#F0552A"), "accent_dim": ("#A8320B", "#FF9A74")},
    ),
    Look(
        key="gameday", name="Gameday", kind="Swiss precision",
        thesis="A campus poster's discipline: white, black and one field of Gator orange. Figures set big enough to be the layout.",
        refuses="Soft shadows and rounded corners on everything.",
        type="Archivo, condensed and heavy for headings and figures, regular width for reading",
        font="Archivo",
        fonts="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@62..125,400..800&display=swap",
        swatches=(("Field", "#FA4616", "#FA4616"), ("Paper", "#FFFFFF", "#000000"), ("Ink", "#000000", "#FFFFFF"),
                  ("Rule", "#D9D9D9", "#2E2E2E"), ("Text orange", "#B83208", "#FF8A5C")),
        signature="The orange band across the top, with where you are cut out of it in black. Square corners, no shadows, heavy rules.",
        risk="The loudest. It reads as a statement on Home and is at its plainest on long forms.",
        palette={"ink": ("#000000", "#FFFFFF"), "ink_soft": ("#3D3D3D", "#C8C8C8"), "ink_mute": ("#6A6A6A", "#8F8F8F"),
                 "grid": ("#D9D9D9", "#2E2E2E"), "accent": ("#FA4616", "#FA4616"), "accent_dim": ("#B83208", "#FF8A5C")},
    ),
    Look(
        key="glass", name="Glass", kind="Spatial glass",
        thesis="After Apple's glass: the navigation floats as one capsule the page scrolls under, and cards and tables "
               "are panes of frosted glass over a pale wash of the two school colours.",
        refuses="Glass laid over nothing, which is only grey. Every pane here has colour or moving content behind it.",
        type="The device's own face: San Francisco on a Mac or iPhone, Inter elsewhere",
        font="-apple-system, BlinkMacSystemFont, Inter",
        fonts="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap",
        swatches=(("Wash, blue", "#BECCFA", "#18235C"), ("Wash, orange", "#FFCDB6", "#4A2413"), ("Paper", "#F2F3F8", "#07080D"),
                  ("Ink", "#0B0D14", "#F4F5FA"), ("Action", "#0064E0", "#1F6FEB"), ("Attention", "#D6400E", "#F0552A")),
        signature="The floating glass capsule of navigation, and a choice of one drawn as a track with the chosen one raised on it. "
                  "Blue acts and orange warns, as in Statement.",
        risk="It leans on the browser's blur: an old laptop draws it slower, and where the device asks for less transparency "
             "it falls back to plain solid cards. About as dense as Statement.",
        palette={"ink": ("#0B0D14", "#F4F5FA"), "ink_soft": ("#363946", "#BEC2D2"), "ink_mute": ("#4B4F5E", "#969BAE"),
                 "grid": ("#E1E3EB", "#2E3242"), "accent": ("#D6400E", "#F0552A"), "accent_dim": ("#9C2E09", "#FF9A74")},
    ),
)}

def chosen(cookies) -> Look | None:
    """The direction this browser asked to see, if it is one of ours."""
    return LOOKS.get(str(cookies.get(COOKIE) or ""))


def clear_glass(cookies) -> bool:
    """Whether this browser asked to see Glass as glass on a device that asks for less transparency."""
    return cookies.get(CLEAR_COOKIE) == "clear"
