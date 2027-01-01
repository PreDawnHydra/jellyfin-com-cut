// Signing in, the account of whoever is here, and the accounts of everyone else.

import { ask, button, call, el, fillIn, form, inputs, toast } from "./kit.js";

export const ROLES = { admin: "Administrator", editor: "Editor", viewer: "Viewer" };
const RANK = { viewer: 1, editor: 2, admin: 3 };
const MEANING = { admin: "Edit breaks, delete breaks from files, manage users", editor: "Edit breaks", viewer: "View only" };
const name = { name: "name", label: "Name", autocomplete: "username" };
const fresh = [{ name: "password", label: "Password", type: "password", autocomplete: "new-password" }, { name: "repeat", label: "Repeat password", type: "password", autocomplete: "new-password" }];

export const may = (user, role) => RANK[user?.role] >= RANK[role];

function matching(values) {
  if (values.password !== values.repeat) throw new Error("The passwords do not match.");
  return values.password;
}

/** Covers everything until somebody signed in. Resolves to the account. */
export function gate(setup) {
  return new Promise((resolve) => {
    const fields = inputs(setup ? [name, ...fresh] : [name, { name: "password", label: "Password", type: "password", autocomplete: "current-password" }]);
    const problem = el("p", { class: "error", role: "alert" }), send = el("button", { class: "main" }, setup ? "Create account" : "Sign in");
    const box = el("dialog", { class: "gate glass", "aria-labelledby": "gate" }, el("form", { onsubmit: async (e) => {
      e.preventDefault();
      send.disabled = true;
      send.textContent = setup ? "Creating account" : "Signing in";
      problem.textContent = "";
      try {
        const values = fields.values(), password = setup ? matching(values) : values.password;
        const { user } = await call(setup ? "setup" : "session", "POST", { name: values.name, password });
        done = true;
        box.close();
        box.remove();
        resolve(user);
      } catch (x) {
        problem.textContent = x instanceof TypeError ? "Scanner not responding." : x.message;
        send.disabled = false;
        send.textContent = setup ? "Create account" : "Sign in";
        fields.last().select();
      }
    } }, el("div", { class: "brand" }, document.querySelector("#bar .brand svg").cloneNode(true), el("span", {}, "Com-Cut")),
    el("h1", { id: "gate" }, setup ? "Create administrator account" : "Sign in"), fields.nodes, problem, send));
    let done = false;
    box.addEventListener("cancel", (e) => e.preventDefault());
    box.addEventListener("close", () => { if (!done) box.showModal(); });
    document.body.append(box);
    box.showModal();
    fields.first().focus();
  });
}

export async function changePassword() {
  if (await form({ title: "Change password", action: "Change password", fields: [{ name: "current", label: "Current password", type: "password", autocomplete: "current-password" }, { ...fresh[0], label: "New password" }, fresh[1]],
    send: (v) => call("session/password", "PUT", { current: v.current, password: matching(v) }) })) toast("Password changed.");
}

/** The page with all accounts. */
export class Users {
  constructor(app, root) {
    this.app = app;
    this.body = el("div", { class: "scroll" });
    this.count = el("span", { class: "soft" });
    root.replaceChildren(el("section", { class: "users content glass panel" }, el("header", {}, el("h1", {}, "Users"), this.count, el("span", { class: "grow" }), button("Add user", () => this.add(), { icon: "plus" })), this.body));
    app.crumbs([["Library", "#/library"], ["Users"]]);
    app.actions([]);
    this.load();
  }

  close() { this.closed = true; }
  update() {}

  async load() {
    try { this.list = await call("users"); } catch (e) { return toast(e.message, true); }
    if (!this.closed) this.draw();
  }

  async act(work, text) {
    try { await work(); if (text) toast(text); } catch (e) { toast(e.message, true); }
    await this.load();
  }

  draw() {
    this.count.textContent = String(this.list.length);
    const date = (t) => (t ? new Date(t * 1000).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" }) : "Never");
    fillIn(this.body, el("table", {}, el("thead", {}, el("tr", {}, ["Name", "Role", "Last sign-in", ""].map((t) => el("th", { scope: "col" }, t)))),
      el("tbody", {}, this.list.map((u) => {
        const own = u.id === this.app.user.id;
        const role = el("select", { "aria-label": `Role of ${u.name}`, disabled: own, title: own ? "You cannot change your own role." : undefined, onchange: () => this.act(() => call(`users/${u.id}`, "PUT", { role: role.value }), "Role changed.") },
          Object.entries(ROLES).map(([value, text]) => el("option", { value }, text)));
        role.value = u.role;
        return el("tr", {}, el("th", { scope: "row" }, u.name, own && el("span", { class: "soft" }, " (you)")), el("td", {}, role), el("td", { class: "soft" }, el("span", { class: "narrow" }, "Last sign-in: "), date(u.seen)), el("td", { class: "buttons" },
          button("Set password", () => (own ? changePassword() : this.password(u))), !own && button("", () => this.remove(u), { icon: "trash", label: `Delete ${u.name}`, kind: "risky" })));
      }))), el("h2", {}, "Roles"), el("dl", { class: "facts" }, Object.entries(ROLES).map(([id, text]) => [el("dt", {}, text), el("dd", {}, MEANING[id])])));
  }

  async add() {
    if (await form({ title: "Add user", action: "Add user", fields: [{ ...name, autocomplete: "off" }, { name: "role", label: "Role", value: "viewer", options: ROLES }, ...fresh],
      send: (v) => call("users", "POST", { name: v.name, role: v.role, password: matching(v) }) })) { toast("User added."); this.load(); }
  }

  async password(u) {
    if (await form({ title: `Set password for ${u.name}`, action: "Set password", text: "This signs the user out on all devices.", fields: fresh, send: (v) => call(`users/${u.id}`, "PUT", { password: matching(v) }) })) toast("Password set.");
  }

  async remove(u) {
    if (await ask({ title: `Delete ${u.name}?`, body: "The user can no longer sign in. Recordings and breaks are not affected.", action: "Delete user", danger: true })) this.act(() => call(`users/${u.id}`, "DELETE"), "User deleted.");
  }
}
