// Draws every .chart on the page from the figure the server sent for the current
// appearance (web/charts.py), and again when the appearance or the content changes.
(() => {
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  const mode = () => {
    const chosen = document.documentElement.dataset.theme;
    return chosen === "light" || chosen === "dark" ? chosen : dark.matches ? "dark" : "light";
  };
  const draw = (root) => {
    if (!window.Plotly) return;
    (root || document).querySelectorAll(".chart").forEach((el) => {
      const source = el.querySelector(`script[data-mode="${mode()}"]`);
      if (!source) return;
      const figure = JSON.parse(source.textContent);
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
  document.body.addEventListener("htmx:afterSwap", (e) => draw(e.target));
})();
