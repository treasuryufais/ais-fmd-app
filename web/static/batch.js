// Choose on every row, apply once (Needs attention: disputes and AI-check flags).
// The page works without this: the bar's button sends whatever is chosen. This counts the
// choices, says when one still needs a detail, and offers "the rest" in one click.
(() => {
  const form = document.querySelector("form[data-batch]");
  if (!form) return;
  const said = form.querySelector("#chosen"), apply = form.querySelector("#apply");
  const noun = form.dataset.noun, idle = said.textContent, plain = apply.textContent;
  const radios = () => [...form.elements].filter((el) => el.type === "radio");
  const plural = (n) => `${n} ${noun}${n === 1 ? "" : "s"}`;

  function refresh() {
    let ready = 0, waiting = 0;
    const chosenRows = new Set();
    for (const radio of radios()) {
      if (!radio.checked) continue;
      chosenRows.add(radio.closest(".row"));
      const detail = radio.dataset.needs && form.elements[radio.dataset.needs];
      if (detail && !detail.value) waiting += 1; else ready += 1;
    }
    document.querySelectorAll(".inbox .row").forEach((row) => row.classList.toggle("chosen", chosenRows.has(row)));
    said.textContent = "";
    if (ready) said.append(Object.assign(document.createElement("b"), { textContent: ready }), " chosen, not saved yet.");
    else said.append(idle);
    if (waiting) said.append(` ${waiting} still ${waiting === 1 ? "needs" : "need"} a detail.`);
    apply.textContent = ready ? `Apply ${plural(ready)}` : plain;
    apply.disabled = !ready && !waiting;   // a row missing a detail can still be sent: the page then says which
  }

  document.querySelectorAll("[data-rest]").forEach((button) => {
    button.hidden = false;
    button.addEventListener("click", () => {
      const names = new Set(radios().filter((r) => r.closest(`#${button.dataset.restIn}`)).map((r) => r.name));
      for (const name of names) {
        if (form.elements[name].value) continue;
        const pick = radios().find((r) => r.name === name && r.value === button.dataset.rest);
        if (pick) pick.checked = true;
      }
      refresh();
    });
  });
  document.addEventListener("change", (e) => { if (e.target.form === form) refresh(); });
  form.addEventListener("reset", () => setTimeout(refresh));
  let sending = false;
  form.addEventListener("submit", () => { sending = true; });
  window.addEventListener("beforeunload", (e) => { if (!sending && radios().some((r) => r.checked)) e.preventDefault(); });
  refresh();
})();
