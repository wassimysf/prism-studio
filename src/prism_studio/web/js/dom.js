// Build elements directly. Text is always set as text, never as HTML, so imported files cannot inject markup.

export function h(tag, props, ...children) {
  const [name, ...classes] = tag.split(".");
  const element = document.createElement(name || "div");
  if (classes.length) element.className = classes.join(" ");
  if (props && (typeof props !== "object" || props instanceof Node || Array.isArray(props))) {
    children.unshift(props);
    props = null;
  }
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) element.addEventListener(key.slice(2), value);
    else if (key in element && typeof value !== "string") element[key] = value;
    else if (key === "value") element.value = value;
    else element.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child !== undefined && child !== null && child !== false) element.append(child);
  }
  return element;
}

export function toast(message, bad = false) {
  const item = h(`div.toast${bad ? ".bad" : ""}`, message);
  document.getElementById("toasts").append(item);
  setTimeout(() => item.remove(), bad ? 8000 : 4000);
}

// Run an action from a button: block double clicks and show any problem.
export async function busy(button, action) {
  if (button) button.disabled = true;
  try {
    return await action();
  } catch (error) {
    toast(error.message, true);
    return undefined;
  } finally {
    if (button) button.disabled = false;
  }
}

export function button(label, action, style = "btn") {
  const element = h(`button.${style}`, { type: "button" }, label);
  element.addEventListener("click", () => busy(element, action));
  return element;
}

export function dialog(content) {
  const element = h("dialog", { onclose: () => element.remove() }, content);
  element.addEventListener("click", (event) => event.target === element && element.close());
  document.body.append(element);
  element.showModal();
  return element;
}

// A form in a dialog. The dialog stays open, with the reason, when saving fails.
export function formDialog({ title, fields, submit, action, intro }) {
  const problem = h("p.problem", { hidden: true, role: "alert" });
  const send = h("button.btn.main", { type: "submit" }, submit);
  const form = h("form", h("h2", title),
    h("div.fields", intro && h("p.muted", intro), fields, problem),
    h("div.foot", h("button.btn", { type: "button", onclick: () => box.close() }, "Cancel"), send));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    send.disabled = true;
    problem.hidden = true;
    try {
      await action(form);
      box.close();
    } catch (error) {
      problem.textContent = error.message;
      problem.hidden = false;
      problem.scrollIntoView({ block: "nearest" });
    } finally {
      send.disabled = false;
    }
  });
  const box = dialog(form);
  return box;
}

export function confirmDialog({ title, text, submit, action }) {
  return formDialog({ title, fields: h("p", text), submit, action });
}

let counter = 0;
export function field(label, control, hint) {
  const id = `f${++counter}`;
  const input = control.matches("input, select, textarea") ? control : control.querySelector("input, select, textarea");
  input.id = id;
  const tip = hint && h("p.hint", { id: `${id}h` }, hint);
  if (tip) input.setAttribute("aria-describedby", `${id}h`);
  return h("div", h("label", { for: id }, label), control, tip);
}

export function select(options, value, props = {}) {
  const element = h("select", props, options.map(([key, label]) => h("option", { value: key }, label)));
  if (value !== undefined && value !== null) element.value = value;
  return element;
}

export const when = (iso) => iso
  ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "Never";
export const bytes = (n) => n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
export const count = (n, one, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;
