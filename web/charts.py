"""
Charts for templates: the Streamlit app's own figures, drawn in the browser.

`ais_fmd/ui/charts.py` builds every chart as a Plotly figure from the theme's
tokens, and has no Streamlit in it, so the new site uses it unchanged and the
charts look the same. Streamlit knows whether the person is in light or dark mode;
a server answering a plain request does not (the default is "whatever the device
says"). So each chart is drawn both ways, both are sent, and static/charts.js
shows the one that matches, and switches if the device does.

In a template:

    {% from "_chart.html" import chart %}
    {{ chart(c.runway, "Bank balance through the end of term") }}
"""

from __future__ import annotations

from collections.abc import Callable

import boot  # noqa: F401
import streamlit_standin
from ais_fmd.ui import theme
from plotly.offline import get_plotlyjs_version

# The plotly.js that matches the installed Python package, from Plotly's own CDN.
# Too large to serve from this app: the host caps a response at 4.5 MB.
PLOTLY_SRC = f"https://cdn.plot.ly/plotly-{get_plotlyjs_version()}.min.js"

MODES = ("light", "dark")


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
            # Inside a <script> block, so the one sequence that could end it is defused.
            drawn[mode] = figure.to_json().replace("</", "<\\/")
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
