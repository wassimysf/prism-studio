import { get, remove } from "./api.js";
import { busy, h, toast } from "./dom.js";
import { apiReference } from "./views/api_reference.js";
import { auditView } from "./views/audit.js";
import { checksView } from "./views/checks.js";
import { loginView } from "./views/login.js";
import { projectView } from "./views/project.js";
import { projectsView } from "./views/projects.js";
import { settingsView } from "./views/settings.js";

const root = document.getElementById("app");
let me = null;
let leave = null; // stops timers of the page being left
let visit = 0;

const routes = [
  [/^\/$/, projectsView, "projects"],
  [/^\/projects\/([\w]+)$/, projectView, "projects"],
  [/^\/audits\/([\w]+)$/, auditView, "projects"],
  [/^\/checks$/, checksView, "checks"],
  [/^\/api$/, apiReference, "api"],
  [/^\/settings(?:\/(\w+))?$/, settingsView, "settings"],
];

function shell(section) {
  const item = (href, label, key) => h("a", { href, "aria-current": section === key ? "page" : null }, label);
  const signOut = h("button", { type: "button" }, "Sign out");
  signOut.onclick = () => busy(signOut, async () => {
    await remove("/session");
    me = null;
    location.hash = "#/";
    start();
  });
  const content = h("main.page", { id: "content", tabIndex: -1 });
  root.replaceChildren(
    h("header.bar", h("div.bar-in",
      h("a.brand", { href: "#/" }, h("img", { src: "/static/icon.svg", alt: "" }), "PRISM Studio"),
      h("nav.nav", { "aria-label": "Main" },
        item("#/", "Projects", "projects"), item("#/checks", "Checks", "checks"), item("#/settings", "Settings", "settings")),
      h("div.who", me.auth_mode !== "none" && h("span", me.name || me.email), me.auth_mode === "password" && signOut))),
    content);
  return content;
}

async function show() {
  const path = location.hash.slice(1) || "/";
  if (!path.startsWith("/")) return; // in-page anchors such as #content
  leave?.();
  leave = null;
  const current = ++visit;
  const match = routes.map(([pattern, view, section]) => [pattern.exec(path), view, section]).find(([m]) => m);
  if (!match) { location.hash = "#/"; return; }
  const [parts, view, section] = match;
  const content = shell(section);
  content.append(h("div.working", h("span.spin"), h("span.muted", "Loading")));
  try {
    const page = await view({ me, param: parts[1], refresh: show });
    if (current !== visit) { page.leave?.(); return; }
    leave = page.leave;
    content.replaceChildren(page.element);
    document.title = page.title ? `${page.title} | PRISM Studio` : "PRISM Studio";
    window.scrollTo(0, 0);
  } catch (error) {
    if (current !== visit || error.status === 401) return;
    content.replaceChildren(h("div.sheet.pad", h("h1", error.status === 404 ? "Not found" : "This page could not be loaded"),
      h("p", error.message), h("p", h("a", { href: "#/" }, "Go to projects"))));
  }
}

async function start() {
  try {
    me = await get("/session");
  } catch (error) {
    root.replaceChildren(h("main.page", h("div.sheet.pad", h("h1", "PRISM Studio"), h("p", error.message))));
    return;
  }
  document.querySelectorAll("dialog").forEach((d) => d.close());
  if (me.signed_in) show();
  else root.replaceChildren(loginView(start));
}

window.addEventListener("hashchange", () => me?.signed_in && show());
window.addEventListener("signed-out", () => { if (me?.signed_in) { toast("You have been signed out.", true); start(); } });
start();
