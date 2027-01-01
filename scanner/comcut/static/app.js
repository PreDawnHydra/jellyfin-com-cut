// Starts everything: the address, the header, and what the scanner reports.

import { changePassword, gate, may, ROLES, Users } from "./account.js";
import { Editor, SHORTCUTS } from "./editor.js";
import { $, button, call, el, icon, length, popover, store, toast, ask } from "./kit.js";
import { Library } from "./library.js";

const THEMES = [["clear", "Clear"], ["graphite", "Graphite"], ["silver", "Silver"]];
const MONTH = 30 * 86400e3;

const app = {
  recordings: [], status: null, view: null, user: null,

  /** Whether the account allows what this role may do. The scanner checks it as well. */
  may(role) { return may(this.user, role); },

  async enter() {
    for (;;) {
      try {
        const { setup, user } = await call("session");
        return user ?? await gate(setup);
      } catch {
        $("banner").hidden = false;
        $("banner").textContent = "Scanner not responding. Reconnecting.";
        await new Promise((r) => setTimeout(r, 3000));
      }
    }
  },

  /** The session ended. What is on the screen stays, unless somebody else signs in. */
  async reenter() {
    if (!this.user) return;
    const was = this.user;
    this.user = null;
    clearTimeout(this.timer);
    const now = await this.enter();
    if (now.id !== was.id || now.role !== was.role) return this.leave();
    this.user = now;
    this.refresh();
  },

  leave() {
    if (this.view instanceof Editor && this.view.dirty) this.view.discard();
    location.hash = "#/library";
    location.reload();
  },

  crumbs(list) {
    document.body.classList.toggle("inside", list.length > 1);
    $("crumbs").replaceChildren(...list.map(([text, href]) => (href ? el("a", { href }, text) : el("b", { "aria-current": "page", title: text }, text))));
    document.title = list.length > 1 ? `${list.at(-1)[0]} – Com-Cut` : "Com-Cut";
  },

  actions(list) { $("actions").replaceChildren(...list); },

  /** The light behind the glass comes from the recording itself. */
  backdrop(r) {
    const source = r?.still != null && document.documentElement.dataset.theme !== "graphite" ? `api/recordings/${r.id}/frame?t=${r.still}&v=${Math.round(r.recorded)}` : "";
    const box = $("backdrop");
    this.behind = r;
    if (box.dataset.source === source) return;
    box.dataset.source = source;
    const old = [...box.children];
    const drop = () => setTimeout(() => old.forEach((n) => n.remove()), 900);
    if (!source) { old.forEach((n) => n.classList.remove("on")); return drop(); }
    const picture = el("img", { alt: "", src: source });
    picture.decode().then(() => { box.append(picture); requestAnimationFrame(() => picture.classList.add("on")); old.forEach((n) => n.classList.remove("on")); drop(); }).catch(() => {});
  },

  async refresh() {
    clearTimeout(this.timer);
    if (!this.user) return;
    try {
      const [status, recordings] = await Promise.all([call("status"), call("recordings")]);
      this.status = status;
      this.recordings = recordings;
      this.offline = false;
      await this.view?.update();
    } catch (e) {
      if (!(e instanceof TypeError) && !(e instanceof SyntaxError)) console.error(e);
      this.offline = true;
    }
    if (!this.user) return;
    this.header();
    const active = this.status?.current?.task === "edit" || this.recordings.some((r) => r.edit?.state === "queued");
    this.timer = setTimeout(() => this.refresh(), active ? 1500 : 5000);
  },

  // --- header ---

  header() {
    const s = this.status, now = s?.current, waiting = s?.waiting ?? 0;
    const problem = this.offline ? "Scanner not responding. Reconnecting." : s && !s.folder_ok ? s.folder_problem : "";
    $("banner").hidden = !problem;
    if ($("banner").textContent !== problem) $("banner").textContent = problem;
    const name = now && this.recordings.find((r) => r.id === now.id)?.title;
    const text = this.offline ? "Offline" : now ? (now.task === "edit" ? "Deleting breaks" : "Analyzing") : waiting ? `${waiting} queued` : "Idle";
    this.stateButton.replaceChildren(el("i", { class: problem ? "dot bad" : now ? "dot busy" : "dot" }), el("span", {}, text));
    this.stateButton.title = name ? `${text}: ${name}` : "Scanner status";
    const alerts = this.alerts();
    this.alertButton.replaceChildren(icon("bell"), alerts.length ? el("em", {}, String(alerts.length)) : "");
    this.alertButton.setAttribute("aria-label", alerts.length ? `Alerts: ${alerts.length}` : "Alerts");
    for (const p of this.panels) p.redraw();
  },

  away() { return Object.fromEntries(Object.entries(store.get("notices", {})).filter(([, t]) => Date.now() - t < MONTH)); },
  alerts() { const away = this.away(); return (this.status?.notices ?? []).filter((n) => !(n.key in away)); },

  buildHeader() {
    this.stateButton = button("Connecting", null, { kind: "quiet state" });
    this.alertButton = button("", null, { icon: "bell", label: "Alerts", kind: "quiet alerts" });
    this.menuButton = button("", null, { icon: "menu", label: "Menu", kind: "quiet" });
    $("global").append(this.stateButton, this.alertButton, this.menuButton);
    const row = (k, v) => [el("dt", {}, k), el("dd", {}, v)];
    const state = popover(this.stateButton, () => {
      const s = this.status;
      if (!s) return el("p", { class: "soft" }, "Scanner not responding.");
      const now = s.current && this.recordings.find((r) => r.id === s.current.id);
      const pad = s.padding;
      return [el("h2", {}, "Scanner"), el("dl", { class: "facts" },
        row("Status", this.offline ? "Offline" : s.current ? (s.current.task === "edit" ? "Deleting breaks" : "Analyzing") : "Idle"), now && row("Recording", now.title),
        row("Queue", String(Math.max(0, s.waiting - (s.current?.task === "analysis" ? 1 : 0)))), row("Recordings", String(s.recordings)), row("Folder", s.folder), row("File access", s.editable ? "Read and write" : "Read-only"),
        row("Recording padding", pad ? `${length(pad.pre)} before, ${length(pad.post)} after` : "Not set"), row("Skip threshold", `${Math.round(s.min_confidence * 100)}% confidence`), row("Version", s.version))];
    }, "Scanner status");
    const alerts = popover(this.alertButton, (close) => {
      const list = this.alerts();
      return [el("h2", {}, "Alerts"), ...(list.length ? list.map((n) => {
        const known = n.recordings.find((id) => this.recordings.some((r) => r.id === id));
        return el("article", { class: n.kind === "lengths" ? "alert info" : "alert" }, el("h3", {}, n.title), el("p", {}, n.text),
          el("div", { class: "buttons" }, known && el("a", { class: "button", href: `#/recording/${known}`, onclick: close }, "Open recording"),
            button("Dismiss", () => { store.set("notices", { ...this.away(), [n.key]: Date.now() }); this.header(); }, { kind: "quiet" })));
      }) : [el("p", { class: "soft" }, "No alerts")])];
    }, "Alerts");
    popover(this.menuButton, (close) => {
      const editor = this.view instanceof Editor && this.view.record ? this.view : null, r = editor?.record, free = r && !editor.locked;
      return [el("h2", {}, "Theme"), el("div", { class: "themes", role: "radiogroup", "aria-label": "Theme" }, THEMES.map(([id, name]) => el("button", { type: "button", role: "radio",
        "aria-checked": String(document.documentElement.dataset.theme === id), class: id, onclick: (e) => {
          this.theme(id);
          for (const b of e.currentTarget.parentNode.children) b.setAttribute("aria-checked", String(b === e.currentTarget));
        } }, el("i"), name))),
      free && el("h2", {}, "Recording"),
      free && r.corrected && !r.edited && button("Reset to detected breaks", () => { close(); editor.reset(); }, { kind: "item" }),
      free && button("Analyze again", () => { close(); editor.reanalyze(); }, { kind: "item" }),
      el("h2", {}, "Account"), el("p", { class: "soft" }, `${this.user.name}, ${ROLES[this.user.role]}`),
      this.may("admin") && el("a", { class: "button item", href: "#/users", onclick: close }, "Users"),
      button("Change password", () => { close(); changePassword(); }, { kind: "item" }),
      button("Sign out", async () => { close(); await call("session", "DELETE"); this.leave(); }, { kind: "item" }),
      el("h2", { class: "desktop" }, "Help"),
      button("Keyboard shortcuts", () => { close(); ask({ title: "Keyboard shortcuts", cancel: "Close", body: el("dl", { class: "facts keys" }, SHORTCUTS.map(([k, v]) => [el("dt", {}, v), el("dd", {}, k.split(" ").map((x) => el("kbd", {}, x)))])) }); }, { kind: "item desktop" })];
    }, "Menu");
    this.panels = [state, alerts];
  },

  theme(id) {
    document.documentElement.dataset.theme = id;
    try { localStorage.setItem("theme", id); } catch { /* storage is blocked */ }
    this.backdrop(this.behind);
    this.view?.line?.draw();
  },

  // --- address ---

  async route() {
    const old = location.hash.match(/^#(\d+)$/); // links made by older versions
    if (old) return location.replace(`#/recording/${old[1]}`);
    const id = Number(location.hash.match(/^#\/recording\/(\d+)$/)?.[1]);
    if (this.view instanceof Editor && this.view.dirty && id !== this.view.id) {
      const wanted = location.hash;
      history.replaceState(null, "", `#/recording/${this.view.id}`);
      if (!await ask({ title: "Discard unsaved changes?", body: "Changes to this recording have not been saved.", action: "Discard" })) return;
      this.view.discard();
      location.hash = wanted;
      return;
    }
    if (id && this.view instanceof Editor && this.view.id === id) return;
    if (location.hash === "#/users" && this.may("admin")) {
      this.view?.close();
      this.view = new Users(this, $("view"));
      return;
    }
    if (!id && this.view instanceof Library) return this.view.draw();
    this.view?.close();
    this.actions([]);
    if (id) {
      const editor = this.view = new Editor(this, $("view"), id);
      $("view").replaceChildren();
      try { await editor.open(); } catch (e) { if (this.view === editor) { toast(e.message, true); location.hash = "#/library"; } }
    } else {
      this.view = new Library(this, $("view"));
      this.crumbs([["Library"]]);
      if (this.status) this.view.update();
    }
  },
};

app.buildHeader();
addEventListener("hashchange", () => app.route());
addEventListener("beforeunload", (e) => { if (app.view instanceof Editor && app.view.dirty) e.preventDefault(); });
matchMedia("(max-width: 860px)").addEventListener("change", () => { // the editor is built for one or the other
  if (app.view instanceof Editor && app.view.record && !app.view.dirty) { const id = app.view.id; app.view.close(); app.view = null; location.hash = `#/recording/${id}`; app.route(); }
});
addEventListener("signedout", () => app.reenter());
app.user = await app.enter();
await app.refresh();
app.route();
