// Events > Plan: dragging events between days (in a month, a week or the whole semester,
// where a drag crosses months), moving around the calendar with the keyboard,
// and the editor. The page works without any of this: every chip, day and button is a
// link or a form.
(() => {
  const root = document.querySelector(".pc-wrap");
  const editor = document.getElementById("planeditor");
  const moveform = document.getElementById("moveform");
  const KEY = "fmd-plan-scroll";

  // Opening the editor, closing it and every change reload the page. Keep the reader where they were.
  const kept = sessionStorage.getItem(KEY);
  sessionStorage.removeItem(KEY);
  if (kept !== null) window.scrollTo(0, Number(kept));
  const keep = () => sessionStorage.setItem(KEY, String(window.scrollY));
  document.addEventListener("click", (event) => { if (event.target.closest("[data-opens-panel]")) keep(); });
  document.addEventListener("submit", (event) => { if (event.target.method === "post") keep(); });

  const visible = (el) => el.offsetParent !== null;
  const chipById = (id) => root && Array.from(root.querySelectorAll(".pc-chip")).find((el) => el.dataset.id === id && visible(el));
  const stops = () => (root ? Array.from(root.querySelectorAll(".pc-open, .pc-add")).filter(visible) : []);
  const rove = (el) => {
    stops().forEach((n) => n.setAttribute("tabindex", "-1"));
    el.setAttribute("tabindex", "0");
  };
  const focusStop = (el, quiet) => { if (el) { rove(el); el.focus({ preventScroll: !!quiet }); } };

  // One tab stop on the month; the arrow keys do the rest. The + on a suggestion answers to the "+" key.
  if (root) {
    const first = stops().find((el) => el.classList.contains("pc-open")) || stops()[0];
    if (first) rove(first);
    root.querySelectorAll(".pc-pick").forEach((el) => el.setAttribute("tabindex", "-1"));
  }

  // After a change the address names what changed: give it the focus back, once the browser
  // has finished going to that address (which takes the focus away again).
  const hash = decodeURIComponent(window.location.hash);
  if (!editor && hash.startsWith("#ev-")) {
    window.addEventListener("load", () => setTimeout(() => {
      const chip = chipById(hash.slice(4));
      if (chip) focusStop(chip.querySelector(".pc-open"), kept !== null);
    }, 150));
  }
  if (!editor && (hash.startsWith("#sg-") || hash === "#games")) {
    const target = document.getElementById(hash.slice(1));
    const fold = target && target.closest("details");
    if (fold) { fold.open = true; if (kept === null) target.scrollIntoView({ block: hash === "#games" ? "start" : "center" }); }
  }

  // "Add all that fit" asks first; the answer takes the focus (a browser skips autofocus
  // on an address that names a place on the page).
  const asking = document.querySelector(".bulkask [autofocus]");
  if (asking && !editor) window.addEventListener("load", () => setTimeout(() => asking.focus(), 150));

  // The tip above the calendar can be put away for good on this device.
  const tip = document.getElementById("plantip");
  if (tip) {
    const hide = tip.querySelector("[data-hides-tip]");
    if (localStorage.getItem("fmd-plan-tip") === "hidden") tip.hidden = true;
    else if (hide) {
      hide.hidden = false;
      hide.addEventListener("click", () => { localStorage.setItem("fmd-plan-tip", "hidden"); tip.hidden = true; });
    }
  }

  if (editor) {
    editor.removeAttribute("open");
    editor.showModal();
    const close = (event) => {
      if (event) event.preventDefault();
      keep();
      const ref = editor.dataset.ref || "";
      window.location.assign(editor.dataset.closed + (/^[ps]:/.test(ref) ? "#ev-" + ref : ""));
    };
    editor.querySelectorAll("[data-closes]").forEach((el) => el.addEventListener("click", close));
    editor.addEventListener("cancel", close);
    editor.addEventListener("click", (event) => { if (event.target === editor) close(event); });

    // The estimate follows the three figures as they are typed.
    const form = document.getElementById("editform");
    const total = document.getElementById("edittotal");
    if (form && total) {
      const money = (n) => "$" + n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      // A figure shown to the cent and left alone keeps its full value, as the server does.
      const figure = (name) => {
        const box = form.elements[name], typed = Math.max(0, Number(box.value) || 0), exact = Number(box.dataset.exact);
        return box.dataset.exact && Math.abs(typed - Math.round(exact * 100) / 100) < 0.005 ? exact : typed;
      };
      form.addEventListener("input", () => {
        const people = Math.floor(figure("people")), head = figure("head"), fixed = figure("fixed");
        total.querySelector("b").textContent = "Estimated cost: " + money(Math.round((fixed + head * people) * 100) / 100);
        total.querySelector("span").textContent = "(" + money(fixed) + " fixed + " + money(head) + " x " + people + " people)";
      });
    }
  }
  if (!root) return;

  const pad = (n) => String(n).padStart(2, "0");
  const iso = (d) => d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  const shifted = (text, days) => {
    const d = new Date(text + "T12:00:00");
    d.setDate(d.getDate() + days);
    return iso(d);
  };
  const dateOf = (el) => { const holder = el.closest("[data-date]"); return holder ? holder.dataset.date : null; };
  const send = (id, day) => {
    if (!moveform) return;
    moveform.elements.id.value = id;
    moveform.elements.date.value = day;
    keep();
    moveform.submit();
  };

  // A click anywhere on an empty part of a day adds an event there, as its number does.
  root.addEventListener("click", (event) => {
    if (event.target.closest(".pc-chip, a, button")) return;
    const day = event.target.closest(".pc-day");
    const add = day && day.querySelector(".pc-add");
    if (add) { keep(); window.location.assign(add.href); }
  });

  // Drag a chip onto another day.
  if (moveform) {
    let dragId = null;
    const clearDrop = () => root.querySelectorAll(".drop, .dragging").forEach((el) => el.classList.remove("drop", "dragging"));
    root.addEventListener("dragstart", (event) => {
      const chip = event.target.closest && event.target.closest('.pc-chip[draggable="true"]');
      if (!chip) { event.preventDefault(); return; }
      dragId = chip.dataset.id;
      event.dataTransfer.setData("text/plain", dragId);
      event.dataTransfer.effectAllowed = "move";
      chip.classList.add("dragging");
    });
    root.addEventListener("dragend", () => { dragId = null; clearDrop(); });
    root.addEventListener("dragover", (event) => {
      const day = dragId && event.target.closest(".pc-day[data-drop]");
      if (!day) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      root.querySelectorAll(".drop").forEach((el) => { if (el !== day) el.classList.remove("drop"); });
      day.classList.add("drop");
    });
    root.addEventListener("drop", (event) => {
      const day = event.target.closest(".pc-day[data-drop]");
      event.preventDefault();
      const id = dragId;
      dragId = null;
      clearDrop();
      if (id && day) send(id, day.dataset.date);
    });
  }

  // Arrow keys move the focus; Alt or Shift with an arrow moves the event; "+" adds a suggestion.
  const neighbour = (el, step) => {
    const from = dateOf(el);
    const target = shifted(from, step);
    const holders = Array.from(root.querySelectorAll(".pc-day[data-date]:not(.out), .pc-agenda-day[data-date]")).filter(visible);
    let holder = holders.find((h) => h.dataset.date === target);
    if (!holder) {
      const beyond = holders.filter((h) => (step > 0 ? h.dataset.date > from : h.dataset.date < from));
      beyond.sort((a, b) => (a.dataset.date < b.dataset.date ? -1 : 1) * (step > 0 ? 1 : -1));
      holder = beyond[0];
    }
    if (!holder) return null;
    const chips = Array.from(holder.querySelectorAll(".pc-open"));
    if (el.classList.contains("pc-open") && chips.length) {
      const own = Array.from(el.closest("[data-date]").querySelectorAll(".pc-open")).indexOf(el);
      return chips[Math.min(Math.max(own, 0), chips.length - 1)];
    }
    return holder.querySelector(".pc-add") || chips[0] || null;
  };
  root.addEventListener("keydown", (event) => {
    const el = event.target;
    const isChip = el.classList && el.classList.contains("pc-open");
    const isDay = el.classList && el.classList.contains("pc-add");
    if (!isChip && !isDay) return;
    const chip = isChip ? el.closest(".pc-chip") : null;
    const key = event.key;
    if (key === " ") { event.preventDefault(); el.click(); return; }
    if (chip && (key === "+" || key === "=")) {
      const plus = chip.querySelector(".pc-pick");
      if (plus) { event.preventDefault(); plus.click(); }
      return;
    }
    if (key === "Home" || key === "End") {
      event.preventDefault();
      const all = stops();
      focusStop(key === "Home" ? all[0] : all[all.length - 1]);
      return;
    }
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[key];
    if (!step) return;
    event.preventDefault();
    if (event.altKey || event.shiftKey) {
      if (chip && chip.getAttribute("draggable") === "true") send(chip.dataset.id, shifted(dateOf(el), step));
      return;
    }
    if (Math.abs(step) === 1) {
      const all = stops();
      focusStop(all[Math.min(Math.max(all.indexOf(el) + step, 0), all.length - 1)]);
    } else {
      focusStop(neighbour(el, step));
    }
  });
})();
