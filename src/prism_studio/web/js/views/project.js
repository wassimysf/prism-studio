import { get, link, patch, post, put, remove } from "../api.js";
import { bytes, busy, button, confirmDialog, count, dialog, field, formDialog, h, select, toast, when } from "../dom.js";
import { strip, verdict } from "../words.js";
import { projectForm } from "./projects.js";
import { previewTable } from "./sources.js";

const ROLE_WORDS = {
  fold: "Fold", split: "Training or held-out", group_id: "Group (patient, customer…)", sample_id: "Sample ID",
  timestamp: "Date or time", y_true: "Actual value", y_pred: "Predicted value", y_score: "Predicted probability",
  year: "Year", value: "Yearly value", run_id: "Run ID", reported: "Was it reported?", target: "Target to predict",
};
const lower = (text) => text[0].toLowerCase() + text.slice(1);
const PROSE = [".md", ".txt", ".pdf"];

export async function projectView({ me, param, refresh }) {
  const [project, reference, providers, sources] = await Promise.all([
    get(`/projects/${param}`), get("/checks"), get("/providers/available"), get("/sources"),
  ]);
  const base = `/projects/${project.id}`;
  const titles = Object.fromEntries(reference.checks.map((c) => [c.id, c.title]));
  const edit = me.can_edit;

  // Files
  const picker = h("input", { type: "file", multiple: true, hidden: true, accept: reference.file_types.join(",") });
  const upload = async (files) => {
    let added = 0;
    for (const file of files) {
      const form = new FormData();
      form.append("file", file);
      try {
        await post(`${base}/files`, form);
        added += 1;
      } catch (error) {
        toast(`${file.name}: ${error.message}`, true);
      }
    }
    if (added) { toast(`Imported ${count(added, "file")}.`); refresh(); }
  };
  picker.onchange = () => upload([...picker.files]);
  const choose = button("Import files", async () => picker.click(), "link");
  const fromApi = sources.length > 0 && button("Import from an API", async () => importDialog(base, sources, refresh), "link");

  const filesSheet = h("section.sheet", h("div.sheet-head", h("h2", "Files"), edit && h("div.actions", choose, fromApi), picker),
    project.artifacts.length ? h("ul.list", project.artifacts.map((a) => fileRow(a, base, edit, refresh)))
      : h("div.empty", h("strong", "Nothing imported yet"),
        h("p", "Import the write-up and the records behind it: split assignments, predictions, run lists, yearly figures."),
        h("p", h("a", { href: "#/checks" }, "See which records each check needs"))));
  if (edit) {
    filesSheet.ondragover = (event) => event.preventDefault();
    filesSheet.ondrop = (event) => { event.preventDefault(); upload([...event.dataTransfer.files]); };
  }

  // Claims
  const documents = project.artifacts.filter((a) => PROSE.includes(a.extension));
  const addClaim = () => claimForm(null, reference.checks, async (body) => { await post(`${base}/claims`, body); refresh(); });
  const suggest = () => suggestDialog(base, documents, providers, titles, refresh);
  const claimsSheet = h("section.sheet", h("div.sheet-head", h("h2", "Claims"), edit && h("div.actions",
    button("Add a claim", async () => addClaim(), "link"),
    documents.length ? button("Find in documents", async () => suggest(), "link") : null)),
    project.claims.length ? h("ul.list", project.claims.map((c) => claimRow(c, base, reference.checks, titles, edit, refresh)))
      : h("div.empty", h("strong", "No claims yet"),
        h("p", "Add what the study says it did or found, one statement at a time. PRISM tests each one against the files.")));

  // Audits
  const run = () => startAudit(base, providers, project);
  const latest = project.audits[0];
  const history = project.audits.length > 0 && h("section.sheet", h("div.sheet-head", h("h2", "Audits")),
    h("ul.list", project.audits.map((a, i) => h("li", h("div.row",
      h("div", h("a", { href: `#/audits/${a.id}` }, when(a.created_at)),
        h("p.muted.small", [a.created_by !== "local" && `Started by ${a.created_by}. `, a.provider_name && `Explained by ${a.provider_name}. `],
          i === 0 && changedSince(project, a) ? "Files or claims have changed since." : "")),
      h("div", h("div", verdict(a)), a.strip.length ? strip(a.strip) : null))))));

  const element = h("div",
    h("div.head", h("div", h("p.trail", h("a", { href: "#/" }, "Projects")), h("h1", project.title),
      project.objective && h("p", project.objective)),
    h("div.actions",
      edit && button("Edit", async () => projectForm(project, async (body) => { await put(base, body); refresh(); })),
      edit && button("Delete", async () => confirmDialog({
        title: "Delete this project?", submit: "Delete project",
        text: `“${project.title}” will be deleted with its ${count(project.artifacts.length, "file")}, `
          + `${count(project.claims.length, "claim")} and ${count(project.audits.length, "audit")}. This cannot be undone.`,
        action: async () => { await remove(base); location.hash = "#/"; },
      }), "btn.danger"),
      edit && button("Run audit", run, "btn.main"))),
    h("div.stack", latest && history, h("div.columns", filesSheet, claimsSheet)));
  if (!project.artifacts.length && edit) element.querySelector(".btn.main").disabled = true;
  return { title: project.title, element };
}

function changedSince(project, audit) {
  return [...project.artifacts, ...project.claims].some((x) => new Date(x.created_at) > new Date(audit.created_at));
}

function fileRow(a, base, edit, refresh) {
  const known = Object.entries(a.recognised);
  const origin = a.origin === "api"
    ? `Imported from ${a.origin_detail.source}, ${count(a.origin_detail.records ?? 1, "record")}. ` : "";
  return h("li", h("div.row", h("div",
    h("h3.break", a.name),
    h("p.muted.small", `${origin}${bytes(a.size_bytes)}. Added ${when(a.created_at)}.`),
    known.length ? h("p.small", "Uses ", known.map(([role, name], i) => [i ? ", " : "", h("code", name), ` as ${lower(ROLE_WORDS[role] || role)}`])) : null,
    a.note && h("p.small.t-needs_review", a.note)),
  h("div.actions",
    button("View", () => viewFile(a, base), "link"),
    edit && a.columns.length ? button("Columns", async () => columnsDialog(a, base, refresh), "link") : null,
    edit && button("Delete", async () => confirmDialog({
      title: "Delete this file?", text: `“${a.name}” will be removed. Finished audits keep their results.`, submit: "Delete file",
      action: async () => { await remove(`${base}/files/${a.id}`); refresh(); },
    }), "link.danger"))));
}

async function viewFile(a, base) {
  const { text, shortened } = await get(`${base}/files/${a.id}/text`);
  const box = dialog(h("div.body", h("h2.break", a.name),
    h("pre.preview", { tabIndex: 0, class: `preview${[".csv", ".tsv", ".py", ".json"].includes(a.extension) ? "" : " wrap"}` }, text || a.note),
    h("p.hint", shortened ? "This is the beginning of the file. Audits read all of it. " : "", `SHA-256 ${a.sha256}`),
    h("div.foot", h("a.btn", { href: link(`${base}/files/${a.id}/content`) }, "Download original"),
      h("button.btn", { type: "button", onclick: () => box.close() }, "Close"))));
}

function columnsDialog(a, base, refresh) {
  const roles = [["", "Not used"], ...Object.entries(ROLE_WORDS)];
  const meaning = Object.fromEntries(Object.entries(a.recognised).reverse().map(([role, name]) => [name, role]));
  const pickers = a.columns.map((name) => [name, select(roles, meaning[name] || "")]);
  formDialog({
    title: "What do these columns mean?",
    intro: "PRISM recognises common names. Change any that it read wrongly.",
    fields: pickers.map(([name, picker]) => field(name, picker)),
    submit: "Save columns",
    action: async () => {
      const map = {};
      for (const [name, picker] of pickers) {
        if (!picker.value) continue;
        if (map[picker.value]) throw new Error(`Two columns are marked “${ROLE_WORDS[picker.value]}”. Choose one.`);
        map[picker.value] = name;
      }
      await patch(`${base}/files/${a.id}`, { column_map: map });
      refresh();
    },
  });
}

function claimRow(c, base, checks, titles, edit, refresh) {
  const used = c.check_ids.length ? c.check_ids : c.detected_checks;
  return h("li", h("p", c.statement),
    h("p.muted.small", used.length ? `Tested by: ${used.map((id) => titles[id].toLowerCase()).join(", ")}.`
      : "No check matches this wording. Edit the claim to choose one."),
    edit && h("div.actions.small",
      button("Edit", async () => claimForm(c, checks, async (body) => { await put(`${base}/claims/${c.id}`, body); refresh(); }), "link"),
      button("Delete", async () => { await remove(`${base}/claims/${c.id}`); toast("Claim deleted."); refresh(); }, "link.danger")));
}

function claimForm(claim, checks, save) {
  const statement = h("textarea", { value: claim?.statement || "", required: true, minLength: 8, maxLength: 3000 });
  const automatic = h("input", { type: "checkbox", checked: !claim?.check_ids.length });
  const boxes = checks.map((c) => [c.id, h("input", { type: "checkbox", checked: Boolean(claim?.check_ids.includes(c.id)) }), c]);
  const manual = h("fieldset", h("legend", "Test it with"),
    h("div.ticks", boxes.map(([, box, c]) => h("label.tick", box, h("span", c.title, h("span.hint", ` ${c.question}`))))));
  const sync = () => { manual.hidden = automatic.checked; };
  automatic.onchange = sync;
  sync();
  formDialog({
    title: claim ? "Edit claim" : "Add a claim",
    fields: [field("Claim", statement, "One testable statement, as the study words it. For example: no patient appears in both training and test data."),
      h("label.tick", automatic, h("span", "Choose the checks from the wording")), manual],
    submit: claim ? "Save changes" : "Add claim",
    action: () => save({
      statement: statement.value,
      check_ids: automatic.checked ? [] : boxes.filter(([, box]) => box.checked).map(([id]) => id),
      source_artifact_id: claim?.source_artifact_id ?? null, source_excerpt: claim?.source_excerpt ?? "",
    }),
  });
}

function suggestDialog(base, documents, providers, titles, refresh) {
  const area = h("div.fields");
  const method = select([["", "Match the wording, on this server"], ...providers.map((p) => [p.id, `Let ${p.name} read a document`])], "");
  const source = select(documents.map((d) => [d.id, d.name]), documents[0].id);
  const sourceField = field("Document", source);
  const notice = h("p.note");
  const find = h("button.btn", { type: "button" }, "Find claims");
  let chosen = [];
  const sync = () => {
    const provider = providers.find((p) => p.id === method.value);
    sourceField.hidden = notice.hidden = !provider;
    if (provider) notice.textContent = `The text of this document is sent to ${provider.host}.`;
  };
  method.onchange = sync;
  sync();
  const load = () => busy(find, async () => {
    area.replaceChildren(h("div.working", h("span.spin"), h("span", "Reading")));
    let found;
    try {
      found = await post(`${base}/claims/suggest`, method.value ? { provider_id: method.value, artifact_id: source.value } : {});
    } catch (error) {
      area.replaceChildren(h("p.problem", error.message));
      return;
    }
    chosen = found.suggestions.map((s) => [h("input", { type: "checkbox", checked: true }), s]);
    area.replaceChildren(
      ...chosen.map(([box, s]) => h("label.tick", box, h("span", s.statement,
        h("span.hint", ` From ${s.file}.${s.check_ids.length ? ` ${s.check_ids.map((id) => titles[id]).join(", ")}.` : ""}`)))),
      found.suggestions.length ? "" : h("p.muted", "No new testable statements were found."),
      found.rejected ? h("p.hint", `${count(found.rejected, "suggestion")} left out because the quote is not in the document.`) : "");
  });
  find.onclick = load;
  formDialog({
    title: "Find claims in documents",
    fields: [providers.length ? [field("How", method), sourceField, notice, h("div", find)] : null, area],
    submit: "Add selected claims",
    action: async () => {
      const picked = chosen.filter(([box]) => box.checked).map(([, s]) => s);
      if (!picked.length) throw new Error("Select at least one claim.");
      for (const s of picked) {
        await post(`${base}/claims`, { statement: s.statement, source_artifact_id: s.artifact_id, source_excerpt: s.quote || s.statement });
      }
      toast(`Added ${count(picked.length, "claim")}.`);
      refresh();
    },
  });
  if (!providers.length) load();
}

function importDialog(base, sources, refresh) {
  const area = h("div");
  const source = select(sources.map((s) => [s.id, s.name]), sources[0].id);
  const inputs = h("div.fields");
  const name = h("input", { maxLength: 150 });
  let boxes = {};
  const values = () => Object.fromEntries(Object.entries(boxes).map(([key, box]) => [key, box.value]));
  const sync = () => {
    const chosen = sources.find((s) => s.id === source.value);
    boxes = Object.fromEntries(chosen.inputs.map((key) => [key, h("input", { required: true, maxLength: 500 })]));
    inputs.replaceChildren(chosen.description ? h("p.muted.small", chosen.description) : "",
      ...Object.entries(boxes).map(([key, box]) => field(key.replaceAll("_", " "), box)));
    area.replaceChildren();
  };
  source.onchange = sync;
  sync();
  const preview = button("Preview", async () => {
    area.replaceChildren(previewTable(await post(`/sources/${source.value}/preview`, { inputs: values() })));
  });
  formDialog({
    title: "Import from an API",
    fields: [field("Data source", source), inputs, field("File name", name, "Optional."), h("div", preview), area],
    submit: "Import records",
    action: async () => {
      const file = await post(`${base}/import`, { source_id: source.value, inputs: values(), file_name: name.value });
      toast(`Imported ${file.name}.`);
      refresh();
    },
  });
}

async function startAudit(base, providers, project) {
  const go = async (providerId) => {
    const audit = await post(`${base}/audits`, { provider_id: providerId || null });
    location.hash = `#/audits/${audit.id}`;
  };
  if (!providers.length) return go(null);
  const options = [["", "No, keep everything on this server"], ...providers.map((p) => [p.id, `Yes, with ${p.name} (${p.model})`])];
  const provider = select(options, "");
  const notice = h("p.note", { hidden: true });
  provider.onchange = () => {
    const p = providers.find((x) => x.id === provider.value);
    notice.hidden = !p;
    if (p) {
      const read = project.artifacts.filter((a) => [...PROSE, ".py"].includes(a.extension)).length;
      notice.textContent = `Claims, check results, column names and excerpts of ${count(read, "document or code file", "documents and code files")} `
        + `are sent to ${p.host}. Rows of data and identifiers stay on this server.`;
    }
  };
  formDialog({
    title: "Run audit",
    intro: "The checks always run on this server and decide the result. A model can explain it in plain words.",
    fields: [field("Should a model explain the result?", provider), notice],
    submit: "Run audit",
    action: () => go(provider.value),
  });
  return undefined;
}
