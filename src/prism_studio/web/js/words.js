import { h } from "./dom.js";

export const STATUS = {
  contradiction: "Contradiction",
  needs_review: "Needs review",
  could_not_run: "Could not run",
  consistent: "Records agree",
  not_applicable: "No records",
};
export const VERDICT = {
  contradicted: ["Contradicted by the records", "contradiction"],
  needs_review: ["Needs review", "needs_review"],
  no_contradiction_found: ["No contradiction found", "consistent"],
  insufficient_evidence: ["Not enough evidence", "could_not_run"],
};
export const OUTCOME = {
  contradicted: ["Contradicted", "contradiction"],
  needs_review: ["Needs review", "needs_review"],
  not_contradicted: ["Records agree", "consistent"],
  untested: ["Not tested", "could_not_run"],
  no_check: ["No check covers this", "could_not_run"],
};
export const AUDIT_STATE = { queued: "Waiting to start", running: "Running", failed: "Failed", cancelled: "Stopped" };

export function strip(statuses) {
  const summary = Object.keys(STATUS).map((s) => [statuses.filter((x) => x === s).length, STATUS[s].toLowerCase()])
    .filter(([n]) => n).map(([n, word]) => `${n} ${word}`).join(", ");
  return h("div.spectrum.small-strip", { role: "img", "aria-label": `Checks: ${summary}`, title: summary },
    statuses.map((s) => h(`span.band.s-${s}`)));
}

export function verdict(audit) {
  if (audit.status !== "completed") return h("span.word.t-could_not_run", AUDIT_STATE[audit.status]);
  const [text, tone] = VERDICT[audit.verdict];
  return h(`span.word.t-${tone}`, text);
}
