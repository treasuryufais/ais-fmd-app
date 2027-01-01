// Draws every .chart on the page from the figure the server sent for the current
// appearance (web/charts.py), and again when the appearance or the content changes.
(() => {
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  const mode = () => {
    const chosen = document.documentElement.dataset.theme;
    return chosen === "light" || chosen === "dark" ? chosen : dark.matches ? "dark" : "light";
  };
  // The server draws a chart for a page's width. In a phone's, a bar's name and its amount go above the bar, where they
  // both fit, and an axis keeps the few numbers there is room for.
  const fit = (figure, width) => {
    if (!width || width >= 480) return figure;
    const { layout, data } = figure, bars = data.find((d) => d.type === "bar" && d.orientation === "h");
    if (!bars) return figure;
    const card = getComputedStyle(document.documentElement).getPropertyValue("--card").trim();
    if (layout.xaxis && !layout.xaxis.tickvals) { delete layout.xaxis.dtick; layout.xaxis.nticks = 4; }
    const beside = (layout.annotations || []).filter((a) => a.xref === "paper" && a.yref === "y");
    if (!beside.length || beside.length !== bars.y.length) return figure;
    beside.forEach((a) => Object.assign(a, { xanchor: "right", xshift: 0, yshift: 17, bgcolor: card, borderpad: 0 }));     // the line for today stops behind a figure
    layout.annotations.push(...beside.map((a) => ({ ...a, x: 0, xanchor: "left", bgcolor: "rgba(0,0,0,0)", text: String(a.y), font: { ...a.font, color: layout.yaxis?.tickfont?.color || a.font?.color } })));
    Object.assign(layout, { margin: { l: 8, r: 8, t: 36, b: 28 }, height: 64 + beside.length * 44 });
    Object.assign(layout.yaxis, { showticklabels: false });
    bars.width = 0.28;
    return figure;
  };
  const draw = (root) => {
    if (!window.Plotly) return;
    (root || document).querySelectorAll(".chart").forEach((el) => {
      const source = el.querySelector(`script[data-mode="${mode()}"]`);
      if (!source) return;
      const figure = fit(JSON.parse(source.textContent), el.clientWidth);
      let plot = el.querySelector(".plot");
      if (!plot) {
        plot = document.createElement("div");
        plot.className = "plot";
        el.appendChild(plot);
      }
      Plotly.react(plot, figure.data, figure.layout, { displayModeBar: false, displaylogo: false, responsive: true, scrollZoom: false, doubleClick: false });
    });
  };
  window.addEventListener("load", () => draw());
  dark.addEventListener("change", () => draw());
  window.matchMedia("(max-width: 640px)").addEventListener("change", () => draw());
  document.body.addEventListener("htmx:afterSwap", (e) => draw(e.target));
})();
