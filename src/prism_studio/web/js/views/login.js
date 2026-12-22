import { post } from "../api.js";
import { field, h } from "../dom.js";

export function loginView(done) {
  const email = h("input", { type: "email", autocomplete: "username", required: true });
  const password = h("input", { type: "password", autocomplete: "current-password", required: true });
  const problem = h("p.problem", { hidden: true, role: "alert" });
  const send = h("button.btn.main", { type: "submit" }, "Sign in");
  const form = h("form", h("div.brand", h("img", { src: "/static/icon.svg", alt: "" }), "PRISM Studio"),
    h("div.fields", field("Email", email), field("Password", password), problem, send));
  form.onsubmit = async (event) => {
    event.preventDefault();
    send.disabled = true;
    problem.hidden = true;
    try {
      await post("/session", { email: email.value, password: password.value });
      done();
    } catch (error) {
      problem.textContent = error.message;
      problem.hidden = false;
      send.disabled = false;
      password.select();
    }
  };
  return h("main.login", form);
}
