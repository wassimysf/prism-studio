import { get, post } from "../api.js";
import { count, field, formDialog, h, when } from "../dom.js";
import { strip, verdict } from "../words.js";

export function projectForm(project, save) {
  const title = h("input", { value: project?.title || "", required: true, minLength: 2, maxLength: 200 });
  const objective = h("textarea", { value: project?.objective || "", maxLength: 5000 });
  return formDialog({
    title: project ? "Edit project" : "New project",
    fields: [field("Title", title), field("What should the audit establish?", objective, "Optional. Appears on the report.")],
    submit: project ? "Save changes" : "Create project",
    action: () => save({ title: title.value, objective: objective.value }),
  });
}

export async function projectsView({ me }) {
  const projects = await get("/projects");
  const create = () => projectForm(null, async (body) => {
    const project = await post("/projects", body);
    location.hash = `#/projects/${project.id}`;
  });
  const start = me.can_edit && h("button.btn.main", { type: "button", onclick: create }, "New project");
  const list = projects.length
    ? h("div.sheet", h("ul.list", projects.map((p) => h("li", h("div.row",
      h("div", h("h3", h("a", { href: `#/projects/${p.id}` }, p.title)),
        h("p.muted.small", `${count(p.files, "file")}, ${count(p.claims, "claim")}. Updated ${when(p.updated_at)}.`)),
      p.latest_audit
        ? h("div", h("div", verdict(p.latest_audit)), p.latest_audit.strip.length ? strip(p.latest_audit.strip) : null)
        : h("span.muted.small", "Not audited yet"))))))
    : h("div.sheet.empty", h("strong", "No projects yet"),
      h("p", "A project holds one study or report: its documents, its records and the claims you want to test."),
      me.can_edit && h("button.btn.main", { type: "button", onclick: create }, "Create your first project"));
  return {
    title: "Projects",
    element: h("div", h("div.head", h("div", h("h1", "Projects")), projects.length ? start : null), list),
  };
}
