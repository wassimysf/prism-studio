// Draws the API reference from the server's own OpenAPI description, so it is always current.
import { get } from "../api.js";
import { h } from "../dom.js";

export async function apiReference({ me }) {
  let spec;
  try {
    spec = await get("/openapi.json");
  } catch (error) {
    if (error.status !== 404) throw error;
    return { title: "API reference", element: h("div.sheet.pad", h("h1", "API reference"), h("p", "The API description is turned off on this server.")) };
  }
  const resolve = (schema) => schema?.$ref ? spec.components.schemas[schema.$ref.split("/").at(-1)] : schema;
  const type = (schema) => {
    if (!schema) return "";
    if (schema.$ref) return type(resolve(schema));
    if (schema.anyOf) return schema.anyOf.map(type).filter((t) => t !== "null").join(" or ");
    if (schema.enum) return schema.enum.map((v) => `"${v}"`).join(" or ");
    if (schema.type === "array") return `list of ${type(schema.items) || "values"}`;
    return schema.format === "binary" || schema.contentMediaType ? "file" : schema.type || "any";
  };
  const groups = new Map();
  for (const [path, operations] of Object.entries(spec.paths)) {
    for (const [method, op] of Object.entries(operations)) {
      const tag = op.tags?.[0] || "Other";
      if (!groups.has(tag)) groups.set(tag, []);
      groups.get(tag).push([method, path, op]);
    }
  }
  const operation = ([method, path, op]) => {
    const rows = (op.parameters || []).map((p) => [p.name, `${type(p.schema)}, in the ${p.in}`, p.required, p.description]);
    for (const content of Object.values(op.requestBody?.content || {})) {
      const schema = resolve(content.schema);
      for (const [name, s] of Object.entries(schema?.properties || {})) rows.push([name, type(s), schema.required?.includes(name), s.description]);
    }
    return h("li", h("details", h("summary", h(`span.method.m-${method}`, method.toUpperCase()), h("code", path), ` ${op.summary}`),
      op.description && h("p.small", op.description),
      rows.length ? h("div.table-wrap", h("table", h("thead", h("tr", h("th", "Field"), h("th", "Type"), h("th", ""))),
        h("tbody", rows.map(([name, kind, required, about]) => h("tr", h("td", h("code", name)), h("td", kind), h("td", required ? "Required. " : "", about || ""))))))
        : h("p.muted.small", "No fields.")));
  };
  const auth = me.auth_mode === "none" ? "" : " -H \"Authorization: Bearer $PRISM_TOKEN\"";
  return {
    title: "API reference",
    element: h("div", h("div.head", h("div", h("p.trail", h("a", { href: "#/settings" }, "Settings")), h("h1", "API reference"),
      h("p", "Everything in this interface is available to programs. ", h("a", { href: "/api/v1/openapi.json" }, "Download the OpenAPI description")))),
    h("div.stack", h("pre.preview.sheet", `curl${auth} ${location.origin}/api/v1/projects`),
      [...groups].map(([tag, items]) => h("section.sheet", h("div.sheet-head", h("h2", tag)), h("ul.list", items.map(operation)))))),
  };
}
