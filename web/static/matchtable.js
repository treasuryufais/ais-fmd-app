// The table of purchases and their likely events. Picking another event accepts the row, so its box ticks itself, and
// the button says how many purchases it will link. The form sends the same thing without this.
(() => {
  const form = document.getElementById("matchform"), button = form?.querySelector("[data-count]");
  if (!button) return;
  const count = () => {
    const chosen = [...form.querySelectorAll("tbody tr")].filter((row) => {
      const pick = row.querySelector("select");
      return pick.value && (row.querySelector("input[name=link]").checked || pick.value !== pick.dataset.was);
    }).length;
    button.textContent = chosen ? `Link ${chosen} ${chosen === 1 ? "purchase" : "purchases"}` : "Link the ticked purchases";
    button.disabled = chosen === 0;
  };
  form.addEventListener("change", (event) => {
    if (event.target.matches("select")) {
      const pick = event.target, box = pick.closest("tr").querySelector("input[name=link]");
      box.disabled = !pick.value;
      box.checked = Boolean(pick.value) && (box.checked || pick.value !== pick.dataset.was);
    } else if (!event.target.checked) {
      // Unticking a row whose event was changed takes the change back too: a changed event counts as a yes.
      const pick = event.target.closest("tr").querySelector("select");
      pick.value = pick.dataset.was;
      event.target.disabled = !pick.value;
    }
    count();
  });
  count();
})();
