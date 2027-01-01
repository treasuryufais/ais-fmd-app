// Attendance: − and + beside each number, a count kept on this phone until it is saved, and what the save bar says.
(() => {
  const KEEP = 12 * 60 * 60 * 1000;                       // an unsaved count from yesterday is not tonight's
  const key = (ref) => "fmd-came-" + ref;
  const store = {                                         // private windows can refuse storage; the page works without it
    get(ref) { try { const kept = JSON.parse(localStorage.getItem(key(ref)) || "null"); return kept && Date.now() - kept.at < KEEP ? kept.n : null; } catch { return null; } },
    set(ref, n) { try { localStorage.setItem(key(ref), JSON.stringify({ n, at: Date.now() })); } catch { /* not kept */ } },
    drop(ref) { try { localStorage.removeItem(key(ref)); } catch { /* nothing kept */ } },
  };

  document.querySelectorAll("form[data-came]").forEach((form) => {
    const steppers = [...form.querySelectorAll("[data-count]")];
    const says = form.querySelector("[data-says]"), bar = form.querySelector("[data-bar]");
    const usual = says ? says.textContent : "";
    const field = (stepper) => stepper.querySelector("input.control");
    const changed = (stepper) => field(stepper).value.trim() !== stepper.dataset.saved;
    const tell = () => {
      const n = steppers.filter(changed).length;
      if (says) says.textContent = n ? `${n} ${n === 1 ? "number" : "numbers"} to save` : usual;
      if (bar) bar.hidden = !n;       // nothing to save, nothing in the way
    };

    steppers.forEach((stepper) => {
      const ref = stepper.dataset.count, input = field(stepper);
      const kept = store.get(ref);
      if (kept !== null && kept !== stepper.dataset.saved && !input.hasAttribute("aria-invalid")) {
        input.value = kept;
        const note = document.createElement("p");
        note.className = "caption small camekept";
        note.textContent = "Your count from before. It isn't saved yet.";
        stepper.closest("li").append(note);
      } else if (kept === stepper.dataset.saved) store.drop(ref);
      const keep = () => { changed(stepper) ? store.set(ref, input.value.trim()) : store.drop(ref); tell(); };
      input.addEventListener("input", keep);
      input.addEventListener("focus", () => input.select());
      stepper.querySelectorAll("[data-by]").forEach((button) => {
        button.hidden = false;
        button.addEventListener("click", () => {
          const now = parseInt(input.value.replace(/\D/g, ""), 10) || 0;
          input.value = Math.max(0, now + Number(button.dataset.by));
          keep();
        });
      });
    });
    form.addEventListener("submit", () => {
      const go = form.querySelector('button[type="submit"]');
      go.textContent = "Saving…";
      go.setAttribute("aria-disabled", "true");
    });
    // Coming back to the page with the Back button brings its old button back too.
    window.addEventListener("pageshow", (event) => { if (event.persisted) window.location.reload(); });
    tell();
  });
})();
