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
  if (!editor && hash === "#games") {
    const target = document.getElementById(hash.slice(1));
    const fold = target && target.closest("details");
    if (fold) { fold.open = true; if (kept === null) target.scrollIntoView({ block: "start" }); }
  }

  // "Add all that fit" asks first; the answer takes the focus (a browser skips autofocus
  // on an address that names a place on the page).
  const asking = document.querySelector(".bulkask [autofocus]");
  if (asking && !editor) window.addEventListener("load", () => setTimeout(() => asking.focus(), 150));

  // The suggestions: a list that opens over the calendar, narrowed by typing.
  const sug = document.getElementById("suggestions");
  const find = document.getElementById("sugfind");
  if (sug) {
    const shut = () => { sug.open = false; };
    document.addEventListener("click", (event) => { if (sug.open && !sug.contains(event.target)) shut(); });
    sug.addEventListener("keydown", (event) => {
      if (event.key === "Escape") { shut(); sug.querySelector("summary").focus(); }
    });
    if (find) {
      const rows = Array.from(sug.querySelectorAll("[data-find]"));
      find.hidden = false;
      find.addEventListener("input", () => {
        const typed = find.value.trim().toLowerCase();
        rows.forEach((row) => { row.hidden = !row.dataset.find.includes(typed); });
        document.getElementById("sugnone").hidden = rows.some((row) => !row.hidden);
      });
      sug.addEventListener("toggle", (event) => {
        if (event.target === sug && sug.open && !asking && matchMedia("(hover: hover)").matches) find.focus();
      });
    }
  }

  // Events ready for the other VPs: the button says how many are ticked and waits for one.
  const bar = document.querySelector("[data-sendbar]");
  if (bar) {
    const form = bar.closest("form"), button = bar.querySelector("button");
    const label = bar.querySelector("[data-send-label]"), says = bar.querySelector("[data-send-says]");
    const idle = says.textContent;
    const count = () => {
      const n = form.querySelectorAll('input[name^="pick"]:checked').length;
      button.disabled = n === 0;
      label.textContent = n ? "Send " + n + " to calendar" : "Send to calendar";
      says.textContent = n ? "Other VPs will see the name, date, time and place. They won't see cost or notes." : idle;
    };
    form.addEventListener("change", count);
    count();
  }

  if (editor) {
    editor.removeAttribute("open");
    editor.showModal();
    const close = (event) => {
      if (event) event.preventDefault();
      keep();
      const ref = editor.dataset.ref || "";
      window.location.assign(editor.dataset.closed + (/^[psc]:/.test(ref) ? "#ev-" + ref : ""));
    };
    editor.querySelectorAll("[data-closes]").forEach((el) => el.addEventListener("click", close));
    editor.addEventListener("cancel", close);
    editor.addEventListener("click", (event) => { if (event.target === editor) close(event); });

    // The cost: one rough figure, or a list of items that adds itself up. Without this script the
    // list is a few plain rows and the server does the adding.
    const form = document.getElementById("editform");
    const total = document.getElementById("edittotal");
    const rows = document.getElementById("itemrows");
    const blank = document.getElementById("itemrow");
    if (form && total && rows && blank && !form.querySelector("fieldset[disabled]")) {
      const rough = document.getElementById("roughcost");
      const fold = document.getElementById("costitems");
      const tools = document.getElementById("itemtools");
      const past = document.getElementById("pastcosts");
      const perHead = tools.querySelector("[data-add-each]");
      const most = Number(rows.dataset.most) || 40;
      const cents = (n) => "$" + n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      const dollars = (n) => "$" + Math.round(n).toLocaleString("en-US");
      const number = (box) => Math.max(0, Number(box.value) || 0);
      const lines = () => Array.from(rows.querySelectorAll(".itemrow"));
      const read = (row) => {
        const [name, each, count] = row.querySelectorAll("input");
        const many = count.value.trim() === "" ? 1 : Math.floor(number(count));
        return { name: name.value.trim(), each: number(each), many, counts: name.value.trim() !== "" || number(each) > 0 };
      };
      const people = () => Math.floor(number(form.elements.people));
      const update = () => {
        let sum = 0, counted = 0;
        lines().forEach((row, n) => {
          const line = read(row);
          row.querySelector("legend").textContent = "Item " + (n + 1);
          row.querySelector(".itemsum").textContent = line.counts ? dollars(line.each * line.many) : "";
          if (line.counts) { sum += line.each * line.many; counted += 1; }
        });
        // With items, their total is the cost and the rough figure is set aside, as the server reads it.
        rough.readOnly = counted > 0;
        total.querySelector("span").textContent = counted ? "Total of your items" : "Estimated cost";
        total.querySelector("b").textContent = cents(counted ? Math.round(sum * 100) / 100 : number(rough));
        fold.querySelector("summary").textContent = "Itemize the cost" + (counted ? " (" + counted + ")" : "");
        if (past) past.hidden = counted > 0;
        const full = lines().length >= most;
        tools.querySelector("[data-add-item]").disabled = full;
        perHead.hidden = people() < 1;
        perHead.disabled = full;
        perHead.textContent = "Add one per person (" + people() + ")";
      };
      const add = (count) => {
        if (lines().length >= most) return;
        const row = blank.content.firstElementChild.cloneNode(true);
        row.querySelector('[name="item_count"]').value = String(Math.max(1, count));
        row.querySelector(".itemdrop").hidden = false;
        rows.appendChild(row);
        fold.open = true;
        update();
        row.querySelector("input").focus();
      };
      // The spare empty rows are for a browser with no script: here, Add item makes a row when it is wanted.
      lines().forEach((row) => { if (!read(row).counts) row.remove(); else row.querySelector(".itemdrop").hidden = false; });
      tools.hidden = false;
      if (past) past.hidden = false;
      tools.querySelector("[data-add-item]").addEventListener("click", () => add(1));
      perHead.addEventListener("click", () => add(people()));
      rows.addEventListener("click", (event) => {
        const drop = event.target.closest(".itemdrop");
        if (!drop) return;
        drop.closest(".itemrow").remove();
        update();
        tools.querySelector("[data-add-item]").focus();
      });
      if (past) past.addEventListener("click", (event) => {
        const use = event.target.closest("[data-use-cost]");
        if (!use) return;
        rough.value = use.dataset.useCost;
        update();
      });
      form.addEventListener("input", update);
      update();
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
