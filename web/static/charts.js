// Draws every .chart on the page from the figure the server sent for the current
// appearance (web/charts.py), and again when the appearance or the content changes.
(() => {
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  const mode = () => {
    const chosen = document.documentElement.dataset.theme;
    return chosen === "light" || chosen === "dark" ? chosen : dark.matches ? "dark" : "light";
  };
  // A design direction being previewed (web/looks.py) swaps the theme's colours and font for its own.
  const lookNote = document.getElementById("lookcharts");
  const look = lookNote ? JSON.parse(lookNote.textContent) : null;
  const triple = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)).join(",");
  const inLook = (text, shade) => {
    if (!look) return text;
    // Two passes through stand-ins, so one colour's new value is never taken for another's old one.
    const pairs = look[shade] || [];
    pairs.forEach(([from], n) => {
      text = text.replace(new RegExp(from, "gi"), `#look${n}#`).split(`rgba(${triple(from)},`).join(`rgba(look${n},`);
    });
    pairs.forEach(([, to], n) => {
      text = text.split(`#look${n}#`).join(to).split(`rgba(look${n},`).join(`rgba(${triple(to)},`);
    });
    return text.replace(/Onest/g, look.font);
  };
  const draw = (root) => {
    if (!window.Plotly) return;
    (root || document).querySelectorAll(".chart").forEach((el) => {
      const source = el.querySelector(`script[data-mode="${mode()}"]`);
      if (!source) return;
      const figure = JSON.parse(inLook(source.textContent, mode()));
      let plot = el.querySelector(".plot");
      if (!plot) {
        plot = document.createElement("div");
        plot.className = "plot";
        el.appendChild(plot);
      }
      Plotly.react(plot, figure.data, figure.layout, { displayModeBar: false, displaylogo: false, responsive: true });
    });
  };
  window.addEventListener("load", () => draw());
  dark.addEventListener("change", () => draw());
  document.body.addEventListener("htmx:afterSwap", (e) => draw(e.target));
})();
