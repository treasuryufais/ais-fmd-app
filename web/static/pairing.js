// Pair charges: 1, 2 and 3 pick an event, N opens "Not for an event", S skips. Never while somebody is typing,
// and only once per page, so a held key can't answer the next charge too.
(() => {
  const page = document.querySelector("[data-pair]");
  if (!page) return;
  let sent = false;
  page.addEventListener("submit", (event) => {
    if (sent) { event.preventDefault(); return; }
    sent = true;
  });
  window.addEventListener("pageshow", () => { sent = false; });
  document.addEventListener("keydown", (event) => {
    if (event.repeat || event.metaKey || event.ctrlKey || event.altKey || sent) return;
    if (event.target.closest("input, select, textarea, [contenteditable]")) return;
    const control = page.querySelector(`[data-key="${CSS.escape(event.key.toLowerCase())}"]`);
    if (!control) return;
    event.preventDefault();
    if (control.tagName === "SUMMARY") {
      control.parentElement.open = true;
      control.parentElement.querySelector("select").focus();
    } else control.click();
  });
})();
