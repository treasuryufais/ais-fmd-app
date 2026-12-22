// Assistant: each answer is added under the last one, as a conversation. The page works
// without this: asking is a plain GET that draws the page again with the answer.
(() => {
  const talk = document.getElementById("talk");
  const box = document.getElementById("ask-q");
  const clear = document.getElementById("ask-clear");
  if (!talk || !box) return;
  document.body.addEventListener("htmx:afterSwap", (event) => {
    if (event.target !== talk) return;
    const last = talk.lastElementChild;
    box.value = "";
    if (clear) clear.hidden = false;
    // The answer is read out by the live region; the box keeps the keyboard for the next question.
    if (last) last.scrollIntoView({ behavior: "smooth", block: "start" });
  });
})();
