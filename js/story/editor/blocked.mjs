// Shows why Rule 1 blocked something, and which passage to rewrite.
import { el } from "./dom.mjs";

export function blockedText(blocked) {
  return el("div", { className: "blocked", attrs: { role: "alert" } },
    el("p", {}, el("strong", { textContent: "Blocked by Rule 1: no sexual content involving anyone under 18." })),
    el("p", { textContent: blocked.reason }),
    blocked.passages.length ? el("p", { className: "small", textContent: blocked.step === "fixed" ? "Please rewrite this:" : "It read the text as a whole. Look at these parts first:" }) : null,
    blocked.passages.map((passage) => el("blockquote", { textContent: passage.where + ": " + passage.text })),
    blocked.model ? el("p", { className: "soft small", textContent: "Checked by " + blocked.model }) : null);
}
