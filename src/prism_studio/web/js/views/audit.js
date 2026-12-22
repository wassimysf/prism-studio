import { get, link, post, remove } from "../api.js";
import { button, confirmDialog, h, toast, when } from "../dom.js";
import { AUDIT_STATE, OUTCOME, STATUS, VERDICT } from "../words.js";

const FINISHED = ["completed", "failed", "cancelled"];

export async function auditView({ me, param }) {
  const [first, reference] = await Promise.all([get(`/audits/${param}`), get("/checks")]);
  const project = await get(`/projects/${first.project_id}`);
  const titles = Object.fromEntries(reference.checks.map((c) => [c.id, c.title]));
  const body = h("div.stack");
  let timer = null;

  const draw = (audit) => {
    body.replaceChildren(...(audit.status === "completed" ? result(audit, titles, project, me) : progress(audit, titles, me)));
  };
  const poll = async () => {
    try {
      const audit = await get(`/audits/${param}`);
      draw(audit);
      if (!FINISHED.includes(audit.status)) timer = setTimeout(poll, 700);
    } catch (error) {
      if (error.status !== 401 && error.status !== 404) timer = setTimeout(poll, 4000);
    }
  };
  draw(first);
  if (!FINISHED.includes(first.status)) timer = setTimeout(poll, 400);

  const element = h("div",
    h("div.head", h("div", h("p.trail", h("a", { href: `#/projects/${project.id}` }, project.title)), h("h1", "Audit"),
      h("p", `Started ${when(first.created_at)}${first.created_by === "local" ? "" : ` by ${first.created_by}`}.`)),
    h("div.actions",
      h("a.btn", { href: link(`/audits/${param}/report.pdf`), "data-report": true }, "Download PDF"),
      h("a.btn", { href: link(`/audits/${param}/report.json`), "data-report": true }, "Download JSON"),
      me.can_edit && button("Delete", async () => confirmDialog({
        title: "Delete this audit?", text: "Its result and reports will be gone. Files and claims stay.", submit: "Delete audit",
        action: async () => { await remove(`/audits/${param}`); location.hash = `#/projects/${project.id}`; },
      }), "btn.danger"))),
    body);
  const observer = new MutationObserver(() => reports());
  const reports = () => element.querySelectorAll("[data-report]").forEach((a) => { a.hidden = !body.querySelector(".verdict"); });
  observer.observe(body, { childList: true });
  reports();
  return { title: "Audit", element, leave: () => { clearTimeout(timer); observer.disconnect(); } };
}

function progress(audit, titles, me) {
  if (audit.status === "failed" || audit.status === "cancelled") {
    return [h("div.sheet.pad", h("h2", AUDIT_STATE[audit.status]), h("p", audit.error || "Someone stopped this audit before it finished."))];
  }
  const [kind, check] = audit.stage.split(":");
  const words = { queued: "Waiting for a free worker", reading: "Reading files", check: `Checking: ${titles[check]}`,
    code: "Reading code", model: `Asking ${audit.model} to explain the result` };
  return [h("div.sheet.pad", h("div.row", h("div.working", { role: "status" }, h("span.spin"), h("span", words[kind] || "Working")),
    me.can_edit && button("Stop", async () => { await post(`/audits/${audit.id}/cancel`); toast("Stopping the audit."); })))];
}

function result(audit, titles, project, me) {
  const r = audit.result;
  const [word, tone] = VERDICT[r.verdict];
  const order = ["contradiction", "needs_review", "could_not_run", "consistent"];
  const active = r.checks.filter((c) => c.status !== "not_applicable").sort((a, b) => order.indexOf(a.status) - order.indexOf(b.status));
  const idle = r.checks.filter((c) => c.status === "not_applicable");
  const jump = (id) => (event) => { event.preventDefault(); document.getElementById(id)?.scrollIntoView({ block: "start" }); };

  return [
    h("section.sheet.verdict", h(`h2.t-${tone}`, word), h("p", r.headline),
      h("div.spectrum.wide", r.checks.map((c) => {
        const parts = [h(`span.band.s-${c.status}`), h("span", c.title), h("span.what", STATUS[c.status])];
        return c.status === "not_applicable" ? h("div.wide-item", parts) : h("a.wide-item", { href: `#${c.id}`, onclick: jump(c.id) }, parts);
      }))),
    r.model_review && modelReview(r.model_review, audit, project, me),
    r.claims.length > 0 && h("section.sheet", h("div.sheet-head", h("h2", "Claims")), h("ul.list", r.claims.map((c) => {
      const [text, shade] = OUTCOME[c.outcome];
      return h("li.claim-row", h(`span.word.t-${shade}`, text), h("div", h("p", c.statement),
        h("p.muted.small", c.note || (c.checks.length ? `Tested by: ${c.checks.map((id) => titles[id].toLowerCase()).join(", ")}.` : ""))));
    }))),
    active.length > 0 && h("section.sheet", h("div.sheet-head", h("h2", "Checks")), h("ul.list", active.map(checkItem))),
    idle.length > 0 && h("section.sheet", h("div.sheet-head", h("h2", "Not checked")),
      h("div.table-wrap", h("table", h("thead", h("tr", h("th", "Check"), h("th", "Import this to run it"))),
        h("tbody", idle.map((c) => h("tr", h("td", c.title), h("td", c.findings[0]?.message || c.records))))))),
    r.unreadable_files.length > 0 && h("section.sheet", h("div.sheet-head", h("h2", "Files that could not be read")),
      h("ul.list", r.unreadable_files.map((f) => h("li", h("h3", f.file), h("p", f.reason))))),
    r.code_notes.length > 0 && h("section.sheet", h("div.sheet-head", h("h2", "Lines of code worth a second look")),
      h("p.lead.muted.small", "These come from reading the code, which PRISM never runs. They are questions for the author and do not affect the result."),
      h("ul.list", r.code_notes.map((n) => h("li", h("p", n.message), h("p.muted.small", `${n.file}, line ${n.line}`), n.code && h("code.codeline", n.code))))),
    h("section.sheet", h("div.sheet-head", h("h2", "About this audit")), h("div.pad.fields",
      h("ul.small", r.limits.map((l) => h("li", l))),
      h("details", h("summary", `Files examined (${r.inputs.length})`), h("div.table-wrap", h("table", h("tbody",
        r.inputs.map((f) => h("tr", h("td", f.name), h("td.break", h("code", f.sha256)))))))),
      h("p.muted.small.break", `PRISM Studio ${r.engine.version}. Finished in ${r.duration_seconds} seconds. Result fingerprint (SHA-256): ${r.digest}`))),
  ].filter(Boolean);
}

function checkItem(c) {
  const shown = c.findings.slice(0, 5);
  const rest = c.findings.slice(5);
  return h("li", { id: c.id }, h("div.row", h("div", h("h3", c.title), h("p.muted.small", c.question)),
    h(`span.word.nowrap.t-${c.status}`, STATUS[c.status])),
  shown.map(finding),
  rest.length > 0 && h("details.finding", h("summary", `${rest.length} more`), rest.map(finding)),
  c.remedy && h("p.remedy", h("strong", "What to do: "), c.remedy));
}

function finding(f) {
  const facts = Object.entries(f.facts || {}).filter(([, v]) => v !== null && v !== "" && !(Array.isArray(v) && !v.length));
  return h(`div.finding.f-${f.status}`, h("p", f.message),
    h("p.muted.small", `From ${f.files.join(", ")}.`, f.examples.length ? ` For example: ${f.examples.join(", ")}.` : ""),
    facts.length > 0 && h("details", h("summary", "Numbers"), h("pre.preview.wrap", JSON.stringify(Object.fromEntries(facts), null, 2))));
}

function modelReview(review, audit, project, me) {
  if (review.status === "failed") {
    return h("section.sheet.pad", h("h2", "The explanation is missing"), h("p", review.error),
      h("p.muted.small", "The checks below ran on this server and are complete."));
  }
  const add = (c) => async (event) => {
    const source = project.artifacts.find((a) => a.name === c.file);
    await post(`/projects/${project.id}/claims`, { statement: c.statement, check_ids: c.check_ids, source_artifact_id: source?.id ?? null, source_excerpt: c.quote });
    toast("Claim added. Run a new audit to test it.");
    event?.target?.remove();
  };
  const dropped = review.rejected.points_without_evidence + review.rejected.unquoted_claims;
  return h("section.sheet", h("div.sheet-head", h("h2", "Explanation"), h("span.muted.small", `Written by ${audit.model}. It did not decide the result.`)),
    h("div.pad.fields", h("p", review.summary),
      review.points.length > 0 && h("ul", review.points.map((p) => h("li", p.text, h("span.muted.small", ` ${p.evidence_ids.join(", ")}`)))),
      review.next_steps.length > 0 && h("div", h("h3", "Suggested next steps"), h("ol", review.next_steps.map((s) => h("li", s)))),
      review.suggested_claims.length > 0 && h("div", h("h3", "Claims you have not listed"), h("ul.list", review.suggested_claims.map((c) =>
        h("li", h("div.row", h("div", h("p", c.statement), h("p.muted.small", `${c.file}: “${c.quote}”`)),
          me.can_edit && button("Add claim", add(c), "link")))))),
      dropped > 0 && h("p.hint", `${dropped} statement${dropped === 1 ? " was" : "s were"} removed because nothing in the evidence supported ${dropped === 1 ? "it" : "them"}.`)));
}
