import { get, patch, post, remove } from "../api.js";
import { button, confirmDialog, dialog, field, formDialog, h, select, toast, when } from "../dom.js";

const ROLES = [["viewer", "Viewer: can read projects and reports"], ["analyst", "Analyst: can also edit projects and run audits"], ["admin", "Administrator: can also manage connections and people"]];
const ROLE = { viewer: "Viewer", analyst: "Analyst", admin: "Administrator" };
const newPassword = () => h("input", { type: "password", autocomplete: "new-password", minLength: 12, maxLength: 256 });

export async function peopleView({ me, refresh }) {
  const users = await get("/users");
  const managed = me.auth_mode === "password";
  const add = () => {
    const email = h("input", { type: "email", required: true, maxLength: 254 });
    const name = h("input", { maxLength: 150 });
    const role = select(ROLES, "analyst");
    const password = newPassword();
    password.required = true;
    formDialog({
      title: "Add a person", submit: "Add person",
      fields: [field("Email", email), field("Name", name), field("Role", role), field("First password", password, "At least 12 characters. They can change it after signing in.")],
      action: async () => { await post("/users", { email: email.value, name: name.value, role: role.value, password: password.value }); refresh(); },
    });
  };
  const edit = (u) => {
    const name = h("input", { value: u.name, maxLength: 150 });
    const role = select(ROLES, u.role);
    const active = h("input", { type: "checkbox", checked: u.is_active });
    const password = newPassword();
    formDialog({
      title: u.email, submit: "Save changes",
      fields: [field("Name", name), field("Role", role), managed && field("New password", password, "Leave this empty to keep the current one. Setting one signs them out everywhere."),
        h("label.tick", active, h("span", "Can sign in"))],
      action: async () => {
        await patch(`/users/${u.id}`, { name: name.value, role: role.value, is_active: active.checked, new_password: password.value || null });
        refresh();
      },
    });
  };
  return h("div", h("div.head", h("div", h("h1", "People"),
    h("p", managed ? "Everyone here can see every project on this server." : "People are added on their first visit through your sign-in system.")),
  managed && h("button.btn.main", { type: "button", onclick: add }, "Add a person")),
  h("div.sheet.table-wrap", h("table", h("thead", h("tr", h("th", "Person"), h("th", "Role"), h("th", "Last seen"), h("th", ""))),
    h("tbody", users.map((u) => h("tr", h("td", h("div", u.name || u.email), u.name && h("div.muted.small", u.email)),
      h("td", ROLE[u.role], u.is_active ? "" : h("span.muted", " (off)")), h("td", when(u.last_seen_at)), h("td", button("Edit", async () => edit(u), "link"))))))));
}

export async function tokensView({ me, refresh }) {
  if (me.auth_mode === "none") {
    return h("div", h("div.head", h("div", h("h1", "Your account"))), h("div.sheet.pad",
      h("p", "Sign-in is off because this server only listens on your own computer. Set PRISM_AUTH_MODE=password to use it with other people.")));
  }
  const tokens = await get("/tokens");
  const create = () => {
    const name = h("input", { required: true, maxLength: 100 });
    const days = select([["30", "30 days"], ["90", "90 days"], ["365", "1 year"], ["", "Never"]], "90");
    formDialog({
      title: "New API token", submit: "Create token",
      intro: "A token lets a program use the API with your role.",
      fields: [field("What is it for?", name), field("Expires after", days)],
      action: async () => {
        const made = await post("/tokens", { name: name.value, expires_in_days: days.value ? Number(days.value) : null });
        refresh();
        const box = dialog(h("div.body", h("h2", "Copy your token now"), h("div.fields", h("p", "It will not be shown again."), h("p.secret", made.token)),
          h("div.foot", button("Copy", async () => { await navigator.clipboard.writeText(made.token); toast("Copied."); }),
            h("button.btn.main", { type: "button", onclick: () => box.close() }, "Done"))));
      },
    });
  };
  const password = () => {
    const current = h("input", { type: "password", autocomplete: "current-password", required: true });
    const next = newPassword();
    next.required = true;
    formDialog({
      title: "Change password", submit: "Change password",
      fields: [field("Current password", current), field("New password", next, "At least 12 characters. You will sign in again with it.")],
      action: async () => {
        await post("/session/password", { current_password: current.value, new_password: next.value });
        toast("Password changed.");
        location.reload();
      },
    });
  };
  return h("div", h("div.head", h("div", h("h1", "Your account"), h("p", `${me.email}, ${ROLE[me.role].toLowerCase()}.`)),
    me.auth_mode === "password" && h("button.btn", { type: "button", onclick: password }, "Change password")),
  h("div.sheet", h("div.sheet-head", h("h2", "API tokens"), h("button.btn", { type: "button", onclick: create }, "New token")),
    tokens.length ? h("ul.list", tokens.map((t) => h("li", h("div.row", h("div", h("h3", t.name),
      h("p.muted.small", `${t.hint} created ${when(t.created_at)}. ${t.expires_at ? `Expires ${when(t.expires_at)}.` : "Does not expire."} Last used: ${when(t.last_used_at).toLowerCase()}.`)),
    button("Revoke", async () => confirmDialog({
      title: "Revoke this token?", text: `Programs that use “${t.name}” will stop working.`, submit: "Revoke token",
      action: async () => { await remove(`/tokens/${t.id}`); refresh(); },
    }), "link.danger")))))
      : h("div.empty", "Create a token to upload files, start audits or fetch reports from a script.")));
}

export async function activityView() {
  const body = h("tbody");
  const more = button("Show older", () => load());
  let last;
  const load = async () => {
    const entries = await get(`/activity?limit=50${last ? `&before=${last}` : ""}`);
    body.append(...entries.map((e) => h("tr", h("td.nowrap", when(e.at)), h("td.break", e.actor || "Unknown"),
      h("td", e.action.replace(/[._]/g, " ")), h("td.break.small", Object.entries(e.detail).filter(([, v]) => v !== "" && v !== false)
        .map(([k, v]) => `${k.replaceAll("_", " ")}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join(", ")))));
    last = entries.at(-1)?.id;
    more.hidden = entries.length < 50;
  };
  await load();
  return h("div", h("div.head", h("div", h("h1", "Activity"), h("p", "Every change on this server, newest first."))),
    h("div.sheet.table-wrap", h("table", h("thead", h("tr", h("th", "When"), h("th", "Who"), h("th", "What"), h("th", "Details"))), body)),
    h("p", more));
}
