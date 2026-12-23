// Events > Charges: the lines of the charge map, dragging a charge onto an event, and the
// panel of the open charge or the open event. The page works without any of this: every charge and button is a
// link or a form, and with scripts off the month is shown as a list instead of a map.
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const map = document.querySelector(".cm");
  const panel = document.querySelector("dialog[data-panel]");     // an open charge, or an open event
  const KEY = "fmd-charges-scroll";
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Opening a charge, closing it and every change reload the page. Keep the reader where they were.
  const kept = sessionStorage.getItem(KEY);
  sessionStorage.removeItem(KEY);
  if (kept !== null) window.scrollTo(0, Number(kept));
  const keep = () => sessionStorage.setItem(KEY, String(window.scrollY));
  document.addEventListener("click", (event) => { if (event.target.closest("[data-opens-panel]")) keep(); });
  document.addEventListener("submit", (event) => { if (event.target.method === "post") keep(); });

  // After a change the address names the charge (#charge-12): give it the focus back, once the
  // browser has finished going to that address (which takes the focus away again).
  const named = /^#charge-(\d+)$/.exec(window.location.hash);
  if (named && !panel) {
    window.addEventListener("load", () => setTimeout(() => {
      for (const el of document.querySelectorAll('[data-charge="' + named[1] + '"] .cm-open')) {
        if (el.offsetParent) { el.focus({ preventScroll: kept !== null }); break; }
      }
    }, 150));
  }

  if (panel) {
    panel.removeAttribute("open");
    panel.showModal();
    // Closing draws the map again without the panel: the selection, and what an event's card does, go with it.
    const close = (event) => {
      if (event) event.preventDefault();
      keep();
      const charge = new URLSearchParams(window.location.search).get("charge");
      window.location.assign(panel.dataset.closed + (charge ? "#charge-" + charge : ""));
    };
    panel.querySelectorAll("[data-closes]").forEach((el) => el.addEventListener("click", close));
    panel.addEventListener("cancel", close);
    panel.addEventListener("click", (event) => { if (event.target === panel) close(event); });
  }
  if (!map) return;

  // Outline an item and its partners (and thicken their lines). Plain hover never dims anything.
  const highlight = (item) => {
    map.querySelectorAll(".hl").forEach((el) => el.classList.remove("hl"));
    if (!item) return;
    const isCharge = item.classList.contains("cm-charge");
    const eventId = item.dataset.event;
    const chargeId = isCharge ? item.dataset.charge : null;
    item.classList.add("hl");
    if (isCharge && eventId) {
      const event = map.querySelector('.cm-event[data-event="' + eventId + '"]');
      if (event) event.classList.add("hl");
    }
    if (!isCharge) map.querySelectorAll('.cm-charge[data-event="' + eventId + '"]').forEach((c) => c.classList.add("hl"));
    map.querySelectorAll(".cm-line").forEach((line) => {
      if (isCharge ? line.dataset.charge === chargeId : line.dataset.event === eventId) line.classList.add("hl");
    });
  };

  const draw = () => {
    const svg = map.querySelector("svg.cm-lines");
    svg.replaceChildren();
    if (!map.offsetParent) return;                 // hidden (narrow screen): nothing to draw
    const base = map.getBoundingClientRect();
    svg.setAttribute("width", map.scrollWidth);
    svg.setAttribute("height", map.scrollHeight);
    // Group the lines by event so each one gets its own slot down the card's left edge.
    const byEvent = {};
    map.querySelectorAll(".cm-charge[data-event]").forEach((charge) => {
      (byEvent[charge.dataset.event] = byEvent[charge.dataset.event] || []).push(charge);
    });
    Object.keys(byEvent).forEach((eventId) => {
      const event = map.querySelector('.cm-event[data-event="' + eventId + '"]');
      if (!event) return;
      const b = event.getBoundingClientRect();
      const group = byEvent[eventId].sort((p, q) => p.getBoundingClientRect().top - q.getBoundingClientRect().top);
      const n = group.length;
      const room = Math.max(0, b.height - 24);
      const step = n > 1 ? Math.min(14, room / (n - 1)) : 0;
      const first = b.top - base.top + Math.max(12, (b.height - step * (n - 1)) / 2);
      group.forEach((charge, i) => {
        const a = charge.getBoundingClientRect();
        const x1 = a.right - base.left, y1 = a.top + a.height / 2 - base.top;
        const x2 = b.left - base.left, y2 = first + i * step;
        const mid = (x1 + x2) / 2;
        const path = document.createElementNS(NS, "path");
        path.setAttribute("d", "M" + x1 + " " + y1 + " C" + mid + " " + y1 + "," + mid + " " + y2 + "," + x2 + " " + y2);
        path.setAttribute("class", "cm-line t-" + charge.dataset.tier);
        path.dataset.charge = charge.dataset.charge;
        path.dataset.event = charge.dataset.event;
        svg.appendChild(path);
      });
    });
    highlight(map.querySelector(".cm-charge.sel"));
  };

  const selected = () => map.querySelector(".cm-charge.sel");
  const over = (event) => {
    const item = event.target.closest(".cm-charge, .cm-event");
    if (item && map.contains(item)) highlight(item);
  };
  map.addEventListener("mouseover", over);
  map.addEventListener("focusin", over);
  map.addEventListener("mouseleave", () => highlight(selected()));
  // Only a selected charge dims the rest, and only after a beat (so a quick click doesn't flash).
  if (map.hasAttribute("data-dim")) setTimeout(() => map.classList.add("has-sel"), reduced ? 0 : 80);

  // Drag a charge onto an event to link it: the drop sends the same form the panel's "Link" does.
  const form = document.getElementById("dropform");
  let dragging = null;
  const settle = () => {
    dragging = null;
    map.classList.remove("is-dragging");
    map.querySelectorAll(".dragging, .over").forEach((el) => el.classList.remove("dragging", "over"));
  };
  map.addEventListener("dragstart", (event) => {
    const charge = event.target.closest('.cm-charge[draggable="true"]');
    if (!charge || !form) return;
    dragging = charge.dataset.charge;
    event.dataTransfer.setData("text/plain", dragging);
    event.dataTransfer.effectAllowed = "move";
    charge.classList.add("dragging");
    map.classList.add("is-dragging");
  });
  map.addEventListener("dragend", settle);
  map.addEventListener("dragover", (event) => {
    const target = event.target.closest(".cm-event[data-drop]");
    map.querySelectorAll(".over").forEach((el) => { if (el !== target) el.classList.remove("over"); });
    if (target && dragging) { event.preventDefault(); target.classList.add("over"); }
  });
  map.addEventListener("drop", (event) => {
    const target = event.target.closest(".cm-event[data-drop]");
    if (!target || !dragging) return;
    event.preventDefault();
    form.elements.charge.value = dragging;
    form.elements.event.value = target.dataset.event;
    settle();
    keep();
    form.submit();
  });

  // After layout, and again whenever the map's size or the page's width changes.
  const again = () => requestAnimationFrame(draw);
  again();
  if (window.ResizeObserver) new ResizeObserver(again).observe(map);
  window.addEventListener("resize", again);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(again);
})();
