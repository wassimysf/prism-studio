import { get, post, put, remove } from "../api.js";
import { button, confirmDialog, count, dialog, field, formDialog, h, select, toast } from "../dom.js";
import { jsonField } from "./providers.js";

export async function sourcesView({ refresh }) {
  const [sources, reference] = await Promise.all([get("/sources"), get("/checks")]);
  const add = () => sourceForm(null, reference, refresh);
  return h("div", h("div.head", h("div", h("h1", "Data sources"),
    h("p", "APIs that hold your records: an experiment tracker, a registry, a data warehouse endpoint. Anyone who can edit projects can import from them.")),
  sources.length ? h("button.btn.main", { type: "button", onclick: add }, "Connect an API") : null),
  sources.length ? h("div.sheet", h("ul.list", sources.map((s) => h("li", h("div.row",
    h("div", h("h3", s.name), s.description && h("p.small", s.description),
      h("p.muted.small", s.host, s.inputs.length ? `. Asks for: ${s.inputs.join(", ").replaceAll("_", " ")}` : "")),
    h("div.actions",
      button("Try it", async () => tryDialog(s), "link"),
      button("Edit", async () => sourceForm(await get(`/sources/${s.id}`), reference, refresh), "link"),
      button("Delete", async () => confirmDialog({
        title: "Delete this data source?", text: `“${s.name}” and its stored credential will be deleted. Files already imported stay.`,
        submit: "Delete data source", action: async () => { await remove(`/sources/${s.id}`); refresh(); },
      }), "link.danger")))))))
    : h("div.sheet.empty", h("strong", "No API connected"),
      h("p", "Connect any HTTP API that returns JSON, CSV or text. You choose which fields become which columns."),
      h("button.btn.main", { type: "button", onclick: add }, "Connect an API")));
}

export function previewTable(p) {
  const known = Object.entries(p.recognised).map(([role, name]) => `${name} as ${role}`).join(", ");
  return h("div.fields", h("p", p.records === null ? `Received one ${p.kind.toUpperCase()} document.` : `The first page has ${count(p.records, "record")}.`),
    known && h("p.muted.small", `PRISM will use ${known}.`), h("pre.preview", { tabIndex: 0 }, p.sample));
}

function tryDialog(source) {
  const boxes = Object.fromEntries(source.inputs.map((key) => [key, h("input", { maxLength: 500 })]));
  const area = h("div");
  const read = button("Read the first page", async () => {
    const inputs = Object.fromEntries(Object.entries(boxes).map(([key, box]) => [key, box.value]));
    area.replaceChildren(h("div.working", h("span.spin"), "Reading"));
    try {
      area.replaceChildren(previewTable(await post(`/sources/${source.id}/preview`, { inputs })));
    } catch (error) {
      area.replaceChildren(h("p.problem", error.message));
    }
  }, "btn.main");
  const box = dialog(h("div.body", h("h2", `Try ${source.name}`), h("div.fields",
    Object.entries(boxes).map(([key, input]) => field(key.replaceAll("_", " "), input)), h("div", read), area),
  h("div.foot", h("button.btn", { type: "button", onclick: () => box.close() }, "Close"))));
  if (!source.inputs.length) read.click();
}

function sourceForm(source, reference, refresh) {
  const o = source?.options || {};
  const text = (value, props = {}) => h("input", { value: value ?? "", spellcheck: "false", ...props });
  const name = text(source?.name, { required: true, maxLength: 100 });
  const description = text(source?.description, { maxLength: 5000 });
  const url = text(source?.url, { required: true, maxLength: 1000, inputMode: "url" });
  const auth = select([["none", "None"], ["bearer", "Bearer token"], ["header", "Key in a header"], ["query", "Key in the URL query"], ["basic", "User name and password"]], o.auth || "none");
  const authName = text(o.auth_name);
  const secret = h("input", { type: "password", autocomplete: "new-password", maxLength: 4000 });
  const env = text(source?.credential_env, { maxLength: 120 });
  const path = text(o.records_path, { placeholder: "data.items" });
  const paging = select([["none", "Everything is in one reply"], ["page", "Page number"], ["offset", "Offset"], ["cursor", "Cursor in the reply"], ["next_url", "Next link in the reply"], ["link_header", "Link header"]], o.pagination || "none");
  const pageParam = text(o.page_param);
  const sizeParam = text(o.size_param, { placeholder: "limit" });
  const size = text(o.page_size, { type: "number", min: 1, max: 10000 });
  const cursorPath = text(o.cursor_path);
  const maxPages = text(o.max_pages, { type: "number", min: 1, max: 1000, placeholder: "100" });
  const method = select([["GET", "GET"], ["POST", "POST"]], o.method || "GET");
  const format = select([["auto", "Detect"], ["json", "JSON"], ["csv", "CSV"], ["text", "Text"]], o.format || "auto");
  const headers = jsonField("Extra headers", o.headers);
  const query = jsonField("Query parameters", o.query, "Values may contain {{placeholders}}.");
  const body = jsonField("Request body", o.body, "Sent as JSON. Values may contain {{placeholders}}.");

  const map = h("div.fields");
  const suggestions = h("datalist", { id: "column-names" }, Object.keys(reference.columns).map((c) => h("option", { value: c })));
  const addRow = (column = "", from = "") => {
    const left = text(column, { "aria-label": "Column in PRISM", placeholder: "Column, such as group_id" });
    left.setAttribute("list", "column-names");
    map.append(h("div.pair", left, text(from, { "aria-label": "Field in the API", placeholder: "Field, such as patient.id" })));
  };
  Object.entries(o.field_map || {}).forEach(([column, from]) => addRow(column, from));

  const authNameField = field("Name of the header or parameter", authName, "X-API-Key or api_key when empty.");
  const secretField = field("Credential", secret, source?.has_credential ? "A credential is saved. Leave this empty to keep it." : "Stored encrypted. For user name and password, enter name:password.");
  const envField = field("Or read it from an environment variable", env, "The name must end in _API_KEY, _TOKEN or _SECRET.");
  const paramField = field("Paging parameter", pageParam);
  const cursorField = field("Where the cursor or link is", cursorPath, "A path in the reply, such as meta.next.");
  const sizes = h("div.pair", field("Page size", size), field("Page size parameter", sizeParam));
  const limit = field("Most pages to read", maxPages);
  const sync = () => {
    authNameField.hidden = !["header", "query"].includes(auth.value);
    secretField.hidden = envField.hidden = auth.value === "none";
    const kind = paging.value;
    sizes.hidden = limit.hidden = kind === "none";
    paramField.hidden = !["page", "offset", "cursor"].includes(kind);
    pageParam.placeholder = kind;
    cursorField.hidden = !["cursor", "next_url"].includes(kind);
    body.element.hidden = method.value !== "POST";
  };
  auth.onchange = paging.onchange = method.onchange = sync;
  sync();

  formDialog({
    title: source ? "Edit data source" : "Connect an API",
    fields: [
      field("Name", name), field("Description", description, "Optional. Shown to people who import from it."),
      field("URL", url, "Use {{name}} for a part that people fill in each time, such as https://tracker.example.org/runs/{{run_id}}/rows"),
      field("Sign-in", auth), authNameField, secretField, envField,
      field("Where the list of records is", path, "A path in the reply. Leave it empty when the reply is the list itself."),
      h("fieldset", h("legend", "Columns"), h("p.hint", "Choose fields and name them. Leave this empty to import every field."), map, suggestions,
        h("div", h("button.link", { type: "button", onclick: () => addRow() }, "Add a column"))),
      field("Paging", paging), paramField, cursorField, sizes, limit,
      h("details", h("summary", "More settings"), h("div.fields", h("div.pair", field("Method", method), field("Reply format", format)),
        body.element, query.element, headers.element)),
    ],
    submit: source ? "Save changes" : "Connect",
    action: async () => {
      const fieldMap = {};
      for (const row of map.children) {
        const [column, from] = [...row.querySelectorAll("input")].map((i) => i.value.trim());
        if (column && from) fieldMap[column] = from;
        else if (column || from) throw new Error("Each column needs both a name and a field.");
      }
      const number = (input) => input.value ? Number(input.value) : undefined;
      const options = {
        auth: auth.value, auth_name: authName.value.trim(), records_path: path.value.trim(), field_map: fieldMap, pagination: paging.value,
        page_param: pageParam.value.trim(), size_param: sizeParam.value.trim(), page_size: number(size), cursor_path: cursorPath.value.trim(),
        max_pages: number(maxPages), first_page: o.first_page, method: method.value, format: format.value,
        headers: headers.read(), query: query.read(), body: method.value === "POST" ? body.read() : undefined,
      };
      for (const key of Object.keys(options)) if (options[key] === "" || options[key] === undefined) delete options[key];
      const payload = { name: name.value, description: description.value, url: url.value, options, credential: secret.value || null, credential_env: env.value };
      const saved = source ? await put(`/sources/${source.id}`, payload) : await post("/sources", payload);
      toast(`Saved ${saved.name}. Use Try it to see the first records.`);
      refresh();
    },
  });
}
