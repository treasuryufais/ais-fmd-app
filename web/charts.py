"""
Charts for templates: the Streamlit app's own figures, drawn in the browser.

`ais_fmd/ui/charts.py` builds every chart as a Plotly figure from the theme's
tokens, and has no Streamlit in it, so the new site uses it unchanged and the
charts are the same ones, in this site's ink and type (`_in_site_colours`). Streamlit knows whether the person is in light or dark mode;
a server answering a plain request does not (the default is "whatever the device
says"). So each chart is drawn both ways, both are sent, and static/charts.js
shows the one that matches, and switches if the device does.

In a template:

    {% from "_chart.html" import chart %}
    {{ chart(c.runway, "Bank balance through the end of term") }}
"""

from __future__ import annotations

from collections.abc import Callable

import re

import boot  # noqa: F401
import streamlit_standin
from ais_fmd.ui import theme
from plotly.offline import get_plotlyjs_version

# The plotly.js that matches the installed Python package, from Plotly's own CDN.
# Too large to serve from this app: the host caps a response at 4.5 MB.
PLOTLY_SRC = f"https://cdn.plot.ly/plotly-{get_plotlyjs_version()}.min.js"

MODES = ("light", "dark")

# A figure is built in the shared theme's colours, which the Streamlit app still uses and this
# branch must not edit. These are this site's for the same roles (static/fmd.css; a test keeps
# the two in step), written into the figure once it is built. Orange is the same in both.
SITE = {
    "light": {"INK": "#0B0D14", "INK_SOFT": "#363946", "INK_MUTE": "#4B4F5E", "GRID": "#E1E3EB", "ACCENT_DIM": "#9C2E09"},
    "dark": {"INK": "#F4F5FA", "INK_SOFT": "#BEC2D2", "INK_MUTE": "#969BAE", "GRID": "#2E3242", "ACCENT_DIM": "#FF9A74"},
}
SITE_FONT = "-apple-system, BlinkMacSystemFont, Inter, system-ui"


def _triple(colour: str) -> str:
    return ",".join(str(int(colour[i:i + 2], 16)) for i in (1, 3, 5))


def _in_site_colours(figure_json: str, mode: str) -> str:
    """The figure with the shared theme's ink, rules and typeface exchanged for this site's."""
    shared = theme.LIGHT if mode == "light" else theme.DARK
    pairs = [(getattr(shared, role), ours) for role, ours in SITE[mode].items() if getattr(shared, role).upper() != ours.upper()]
    # Two passes through stand-ins, so one colour's new value is never taken for another's old one.
    for n, (old, _) in enumerate(pairs):
        figure_json = re.sub(re.escape(old), f"#site{n}#", figure_json, flags=re.I)
        figure_json = re.sub(r"rgba\(\s*" + r",\s*".join(_triple(old).split(",")) + r"\s*,", f"rgba(site{n},", figure_json)
    for n, (_, new) in enumerate(pairs):
        figure_json = figure_json.replace(f"#site{n}#", new).replace(f"rgba(site{n},", f"rgba({_triple(new)},")
    return figure_json.replace("Onest, -apple-system, BlinkMacSystemFont", SITE_FONT).replace("Onest", "Inter")


def draw(build: Callable[[theme.Tokens], object], *, height: int | None = None) -> dict[str, str]:
    """
    `build(tokens)` returns a figure; the answer is its JSON for each mode.

    The grounds are forced transparent and the template attached per figure, as
    `shell.chart` does, so a chart sits on its card rather than on a white box.
    """
    drawn = {}
    for mode in MODES:
        with streamlit_standin.drawing(mode):
            figure = build(theme.tokens())
            figure.update_layout(
                template=theme.build_template(),
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
            )
            if height is not None:
                figure.update_layout(height=height)
            _label_fixed_ticks(figure)
            _hold_still(figure)
            # Inside a <script> block, so the one sequence that could end it is defused.
            drawn[mode] = _in_site_colours(figure.to_json(), mode).replace("</", "<\\/")
    return drawn


def _label_fixed_ticks(figure) -> None:
    """
    Write out the labels of an axis whose ticks are listed by value.

    The plotly.js this site loads (4.1) leaves `ticksuffix` and `tickprefix` off
    such ticks, so "0%  50%  100%" on Committee budgets came out "0  50  100". The
    plotly.js inside Streamlit adds them. Spelling the labels out reads the same
    in both.
    """
    for axis in list(figure.select_xaxes()) + list(figure.select_yaxes()):
        if axis.tickvals is None or axis.ticktext is not None:
            continue
        prefix, suffix = axis.tickprefix or "", axis.ticksuffix or ""
        if prefix or suffix:
            axis.ticktext = [f"{prefix}{value:g}{suffix}" for value in axis.tickvals]


def _hold_still(figure) -> None:
    """
    A chart is a picture of the figures beside it: nothing on the page can change its scale.

    Plotly's own default is that a drag across a chart zooms into what was dragged over, and a
    double tap zooms back out. On a phone a thumb scrolling past did exactly that to the
    My Committee bars: every bar ran the full width and the amounts left the picture, with
    nothing to say so and no way back but reloading. Half the shared charts lock their axes
    themselves; this locks the rest. Hovering or tapping a point still shows its value.
    """
    figure.update_layout(dragmode=False)
    figure.update_xaxes(fixedrange=True)
    figure.update_yaxes(fixedrange=True)
