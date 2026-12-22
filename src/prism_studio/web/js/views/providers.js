import { get, post, put, remove } from "../api.js";
import { button, confirmDialog, field, formDialog, h, select, toast } from "../dom.js";

export function jsonField(label, value, hint) {
  const input = h("textarea.code", { value: value && Object.keys(value).length ? JSON.stringify(value, null, 2) : "", spellcheck: "false", rows: 3 });
  return {
    element: field(label, input, hint),
    read() {
      if (!input.value.trim()) return undefined;
      let parsed;
      try { parsed = JSON.parse(input.value); } catch { throw new Error(`${label}: this is not valid JSON.`); }
      if (typeof parsed !== "object" || Array.isArray(parsed)) throw new Error(`${label}: enter a JSON object, such as {"name": "value"}.`);
      return parsed;
    },
    write(next) { input.value = next ? JSON.stringify(next, null, 2) : ""; },
  };
}

export async function providersView({ refresh }) {
  const [providers, { presets, kinds }] = await Promise.all([get("/providers"), get("/providers/presets")]);
  const add = () => providerForm(null, presets, kinds, refresh);
  return h("div", h("div.head", h("div", h("h1", "Model connections"),
    h("p", "Optional. A connected model can explain audits and read claims from documents. It never decides a result.")),
  providers.length ? h("button.btn.main", { type: "button", onclick: add }, "Connect a model") : null),
  providers.length ? h("div.sheet", h("ul.list", providers.map((p) => h("li", h("div.row",
    h("div", h("h3", p.name, p.is_default ? h("span.muted", " (default)") : "", p.is_enabled ? "" : h("span.muted", " (off)")),
      h("p.small.break", p.model), h("p.muted.small.break", `${kinds[p.kind]}, ${p.base_url}`)),
    h("div.actions",
      button("Test", async () => {
        const r = await post(`/providers/${p.id}/test`);
        toast(`${p.name} answered correctly in ${r.seconds} s.`);
      }, "link"),
      button("Edit", async () => providerForm(p, presets, kinds, refresh), "link"),
      button("Delete", async () => confirmDialog({
        title: "Delete this connection?", text: `“${p.name}” and its stored key will be deleted. Finished audits keep their text.`,
        submit: "Delete connection", action: async () => { await remove(`/providers/${p.id}`); refresh(); },
      }), "link.danger")))))))
    : h("div.sheet.empty", h("strong", "No model connected"),
      h("p", "PRISM works fully without one. Connect OpenAI, Azure, Anthropic, Gemini, a local model, or any JSON API."),
      h("button.btn.main", { type: "button", onclick: add }, "Connect a model")));
}

function providerForm(provider, presets, kinds, refresh) {
  const o = provider?.options || {};
  const preset = select(presets.map((p) => [p.id, p.label]), presets[0].id);
  const hint = h("p.hint", { hidden: true });
  const name = h("input", { value: provider?.name || "", required: true, maxLength: 100 });
  const kind = select(Object.entries(kinds), provider?.kind || "openai");
  const url = h("input", { value: provider?.base_url || "", required: true, type: "text", inputMode: "url", maxLength: 500, spellcheck: "false" });
  const models = h("datalist", { id: "model-names" });
  const model = h("input", { value: provider?.model || "", required: true, maxLength: 200, spellcheck: "false" });
  model.setAttribute("list", "model-names");
  const key = h("input", { type: "password", autocomplete: "new-password", maxLength: 4000 });
  const env = h("input", { value: provider?.api_key_env || "", maxLength: 120, spellcheck: "false" });
  const text = (value, props = {}) => h("input", { value: value ?? "", spellcheck: "false", ...props });
  const tokens = text(o.max_output_tokens, { type: "number", min: 256, max: 200000, placeholder: "4096" });
  const structured = select([["auto", "Automatic"], ["json_schema", "JSON Schema"], ["json_object", "JSON mode"], ["prompt", "Instructions only"]], o.structured_output || "auto");
  const authHeader = text(o.auth_header);
  const authScheme = text(o.auth_scheme);
  const tokenField = text(o.token_limit_field, { placeholder: "max_tokens" });
  const version = text(o.api_version, { placeholder: "2023-06-01" });
  const headers = jsonField("Extra headers", o.headers);
  const query = jsonField("Extra query parameters", o.query);
  const extra = jsonField("Extra body fields", o.extra_body, "Merged into every request. For example a reasoning or temperature setting your model supports.");
  const template = jsonField("Request body", o.body_template, "Placeholders: {{model}}, {{system}}, {{prompt}}, {{schema}}, {{max_output_tokens}}.");
  const path = text(o.response_path, { placeholder: "choices.0.message.content" });
  const enabled = h("input", { type: "checkbox", checked: provider ? provider.is_enabled : true });
  const main = h("input", { type: "checkbox", checked: Boolean(provider?.is_default) });

  const pathField = field("Where the answer is in the reply", path, "A path such as output.0.text.");
  const versionField = field("API version", version);
  const tokenNameField = field("Name of the token limit field", tokenField);
  const presetHeaders = { schemeSet: "auth_scheme" in o };
  const sync = () => {
    const custom = kind.value === "http";
    template.element.hidden = pathField.hidden = !custom;
    extra.element.hidden = custom;
    versionField.hidden = kind.value !== "anthropic";
    tokenNameField.hidden = kind.value !== "openai";
  };
  const apply = () => {
    const p = presets.find((x) => x.id === preset.value);
    kind.value = p.kind;
    url.value = p.base_url;
    if (!name.value || presets.some((x) => x.label === name.value)) name.value = p.label;
    authHeader.value = p.options.auth_header || "";
    authScheme.value = p.options.auth_scheme || "";
    presetHeaders.schemeSet = "auth_scheme" in p.options;
    tokenField.value = p.options.token_limit_field || "";
    template.write(p.options.body_template);
    path.value = p.options.response_path || "";
    hint.textContent = p.hint || "";
    hint.hidden = !p.hint;
    sync();
  };
  authScheme.oninput = () => { presetHeaders.schemeSet = true; };
  preset.onchange = apply;
  kind.onchange = sync;
  if (provider) sync(); else apply();
  const load = provider && button("List available models", async () => {
    const found = (await get(`/providers/${provider.id}/models`)).models;
    models.replaceChildren(...found.map((m) => h("option", { value: m })));
    toast(found.length ? `${found.length} models found. Type in the model field to choose one.` : "The API returned no models.");
  }, "link");

  formDialog({
    title: provider ? "Edit connection" : "Connect a model",
    fields: [
      provider ? null : h("div", field("Service", preset), hint),
      field("Name", name),
      h("div", field("Model", model, "Exactly as the service names it."), models, load),
      field("Base URL", url),
      field("API key", key, provider?.has_key ? "A key is saved. Leave this empty to keep it." : "Stored encrypted. It is never shown again. Leave it empty if the server needs none."),
      h("details", { open: Boolean(provider?.api_key_env) || kind.value === "http" }, h("summary", "More settings"), h("div.fields",
        field("API format", kind),
        template.element, pathField,
        field("Read the key from an environment variable instead", env, "For secret managers. The name must end in _API_KEY, _TOKEN or _SECRET."),
        h("div.pair", field("Max output tokens", tokens), field("How to ask for JSON", structured)),
        h("div.pair", field("Header for the key", authHeader, "Empty for the usual one."), field("Word before the key", authScheme, "For example Bearer.")),
        tokenNameField, versionField, headers.element, query.element, extra.element)),
      h("label.tick", enabled, h("span", "People can use this connection")),
      h("label.tick", main, h("span", "List it first")),
    ],
    submit: provider ? "Save changes" : "Connect",
    action: async () => {
      const options = {
        max_output_tokens: tokens.value ? Number(tokens.value) : undefined, structured_output: structured.value,
        auth_header: authHeader.value.trim() || undefined, auth_scheme: presetHeaders.schemeSet ? authScheme.value.trim() : undefined,
        token_limit_field: kind.value === "openai" ? tokenField.value.trim() || undefined : undefined,
        api_version: kind.value === "anthropic" ? version.value.trim() || undefined : undefined,
        headers: headers.read(), query: query.read(), extra_body: kind.value === "http" ? undefined : extra.read(),
        body_template: kind.value === "http" ? template.read() : undefined, response_path: kind.value === "http" ? path.value.trim() : undefined,
        usage_path: o.usage_path, method: o.method,
      };
      const body = {
        name: name.value, kind: kind.value, base_url: url.value, model: model.value, options,
        api_key: key.value || null, api_key_env: env.value, is_enabled: enabled.checked, is_default: main.checked,
      };
      const saved = provider ? await put(`/providers/${provider.id}`, body) : await post("/providers", body);
      toast(`Saved ${saved.name}. Use Test to check that it answers.`);
      refresh();
    },
  });
}
