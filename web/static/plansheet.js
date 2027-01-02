// The plan as a spreadsheet: a row to type in is always waiting, the total keeps up, Enter goes down a row as it does in
// Excel, cells copied from Excel or Sheets land in cells, and leaving with changes not saved asks first. The form
// saves without any of it.
(() => {
  document.querySelector(".notice.error[role=alert]")?.scrollIntoView({ block: "center" });
  const form = document.getElementById("sheet"), table = form?.querySelector(".plansheet");
  if (!table || !form.querySelector("[data-add-row]")) return;       // nothing to type in for someone who only looks
  const body = table.tBodies[0], most = Number(table.dataset.most), add = form.querySelector("[data-add-row]");
  const cells = ["title", "day", "start", "end", "place", "owner", "people", "cost", "note"];
  const box = (row, cell) => row.querySelector(`[name^="${cell}-"]`);
  let dirty = Boolean(form.querySelector(".notice.error"));

  const grow = () => {
    if (body.rows.length >= most) return null;
    const at = body.rows.length, row = body.rows[at - 1].cloneNode(true);
    row.querySelectorAll("input").forEach((input) => {
      input.name = input.name.replace(/-\d+$/, "-" + at);
      input.setAttribute("aria-label", (input.getAttribute("aria-label") || "").replace(/\d+$/, at + 1));
      if (input.type === "checkbox") input.checked = false; else input.value = "";
    });
    row.querySelectorAll("select").forEach((select) => {
      select.name = select.name.replace(/-\d+$/, "-" + at);
      select.setAttribute("aria-label", (select.getAttribute("aria-label") || "").replace(/\d+$/, at + 1));
      select.selectedIndex = 0;
    });
    if (!box(row, "cost")) {                       // the last row's cost was made of items: a new row's is typed
      const cost = document.createElement("input");
      Object.assign(cost, { className: "control num", name: "cost-" + at, inputMode: "decimal", autocomplete: "off" });
      cost.setAttribute("aria-label", "Cost, row " + (at + 1));
      row.querySelector('[data-label="Cost"]').replaceChildren(cost);
    }
    row.classList.remove("going");
    delete row.dataset.away;
    row.querySelector(".sheetwait")?.remove();
    box(row, "cost").placeholder = "";
    body.append(row);
    add.hidden = body.rows.length >= most;
    return row;
  };
  const amount = (text) => Number(String(text || "").replace(/[$,\s]/g, "")) || 0;
  const sum = () => {
    let all = 0, away = 0, people = 0;
    for (const row of body.rows) {
      const off = box(row, "remove").checked;
      row.classList.toggle("going", off);
      for (const c of ["day", "start", "end"]) box(row, c).classList.toggle("unset", !box(row, c).value);
      if (off) continue;
      const cost = amount(box(row, "cost")?.value ?? row.querySelector(".itemcost")?.dataset.cost);
      all += cost;
      people += amount(box(row, "people").value);
      if ("away" in row.dataset) away += cost;
    }
    const show = (at, value) => { const cell = table.querySelector(at); if (cell) cell.textContent = value; };
    const money = (value) => value.toLocaleString("en-US", { style: "currency", currency: "USD" });
    show("[data-total]", money(all));
    show("[data-own]", money(all - away));
    show("[data-apart]", money(away));
    show("[data-people]", people ? people.toLocaleString("en-US") : "");
  };
  // Only an idea can be sent: the tick goes once its stage says it is on the calendar.
  const stages = () => {
    for (const row of body.rows) {
      const pick = box(row, "pick"), stage = box(row, "stage");
      if (!pick || !stage) continue;
      pick.disabled = stage.value !== "idea";
      if (pick.disabled) pick.checked = false;
      pick.closest(".tick").style.visibility = pick.disabled ? "hidden" : "";
    }
  };
  const changed = (row) => {
    dirty = true;
    stages();
    sum();
    if (row === body.rows[body.rows.length - 1] && cells.some((c) => box(row, c)?.value)) grow();
  };
  // "3/14/2027" or "Mar 14 2027", as a spreadsheet has it, to the way a date field wants it.
  const asDay = (text) => {
    if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return text;
    const day = new Date(text);
    return Number.isNaN(day.valueOf()) ? "" : [day.getFullYear(), String(day.getMonth() + 1).padStart(2, "0"), String(day.getDate()).padStart(2, "0")].join("-");
  };
  // "6:30 PM", "7pm" or "18:30" to the way a time field wants it.
  const asTime = (text) => {
    const at = /^(\d{1,2})(?::(\d{2}))?(?::\d{2})?\s*([ap])?\.?(?:m\.?)?$/i.exec(text);
    if (!at || (!at[2] && !at[3]) || (at[3] && (at[1] < 1 || at[1] > 12)) || at[1] > 23 || at[2] > 59) return "";
    const hour = at[3] ? (at[1] % 12) + (at[3].toLowerCase() === "p" ? 12 : 0) : Number(at[1]);
    return String(hour).padStart(2, "0") + ":" + (at[2] || "00");
  };
  const fits = { date: asDay, time: asTime };

  add.hidden = body.rows.length >= most;
  add.addEventListener("click", () => { const row = grow(); if (row) box(row, "title").focus(); });
  table.addEventListener("input", (e) => changed(e.target.closest("tr")));
  table.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.target.type === "checkbox" || e.target.tagName === "SELECT" || !e.target.name) return;
    e.preventDefault();
    const row = e.target.closest("tr"), cell = e.target.name.replace(/-\d+$/, "");
    const next = e.shiftKey ? row.previousElementSibling : row.nextElementSibling || grow();
    const to = next && box(next, cell);
    if (to) { to.focus(); if (!fits[to.type]) to.select(); }
  });
  table.addEventListener("paste", (e) => {
    const text = e.clipboardData?.getData("text/plain") || "";
    if (!/[\t\n]/.test(text.trimEnd()) || !e.target.name) return;     // one cell: the browser does it
    e.preventDefault();
    let row = e.target.closest("tr");
    const from = cells.indexOf(e.target.name.replace(/-\d+$/, ""));
    for (const line of text.replace(/\r/g, "").trimEnd().split("\n")) {
      if (!row) break;
      line.split("\t").forEach((value, i) => {
        const to = cells[from + i] && box(row, cells[from + i]);
        if (to) to.value = (fits[to.type] || String)(value.trim());
      });
      row = row.nextElementSibling || grow();
    }
    dirty = true;
    sum();
  });
  form.addEventListener("submit", () => { dirty = false; });
  window.addEventListener("beforeunload", (e) => { if (dirty) e.preventDefault(); });
  sum();
})();
