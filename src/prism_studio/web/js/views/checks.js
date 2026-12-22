import { get, link } from "../api.js";
import { h } from "../dom.js";

export async function checksView() {
  const { checks, columns, file_types: types } = await get("/checks");
  return {
    title: "Checks",
    element: h("div",
      h("div.head", h("div", h("h1", "Checks"),
        h("p", "Each check recomputes something from your own records. Import the files it needs and it runs by itself."))),
      h("div.stack",
        h("section.sheet", h("ul.list", checks.map((c) => h("li", h("h3", c.title), h("p", c.question),
          h("p.muted.small", c.records, c.needs_claim ? " A problem counts as a contradiction only when a claim covers it." : ""),
          h("p.small", "Empty templates: ", c.templates.map((t, i) => [i ? ", " : "", h("a", { href: link(`/checks/templates/${t}`) }, t)])))))),
        h("section.sheet", h("div.sheet-head", h("h2", "Column names PRISM recognises")),
          h("p.lead.muted.small", `Capital letters, spaces and dashes do not matter, and you can choose columns by hand after importing. File types: ${types.join(", ")}.`),
          h("div.table-wrap", h("table", h("thead", h("tr", h("th", "Column"), h("th", "Also recognised as"))),
            h("tbody", Object.entries(columns).map(([name, aliases]) => h("tr", h("td", h("code", name)),
              h("td", aliases.filter((a) => a !== name).join(", ")))))))))),
  };
}
