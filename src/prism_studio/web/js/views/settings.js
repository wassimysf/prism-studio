import { h } from "../dom.js";
import { activityView, peopleView, tokensView } from "./people.js";
import { providersView } from "./providers.js";
import { sourcesView } from "./sources.js";

export async function settingsView(context) {
  const { me } = context;
  const sections = [
    me.is_admin && ["models", "Model connections", providersView],
    me.is_admin && ["sources", "Data sources", sourcesView],
    me.is_admin && me.auth_mode !== "none" && ["people", "People", peopleView],
    me.is_admin && ["activity", "Activity", activityView],
    ["account", "Your account", tokensView],
    ["api", "API reference", null],
  ].filter(Boolean);
  const current = sections.find(([key, , view]) => key === context.param && view) || sections.find(([, , view]) => view);
  const page = await current[2](context);
  return {
    title: current[1],
    element: h("div.with-side",
      h("nav.side", { "aria-label": "Settings" }, sections.map(([key, label]) => h("a", {
        href: key === "api" ? "#/api" : `#/settings/${key}`, "aria-current": key === current[0] ? "page" : null,
      }, label))),
      page),
  };
}
