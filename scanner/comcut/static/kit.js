// Small helpers shared by every screen.

export const $ = (id) => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null) continue;
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k === "class") node.className = v;
    else if (k === "style") node.style.cssText = v;
    else if (k === "data") Object.assign(node.dataset, v);
    else if (k in node && k !== "list") node[k] = v;
    else node.setAttribute(k, v);
  }
  node.append(...children.flat(3).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

const ICONS = {
  back: "M10 3 5 8l5 5", next: "m6 3 5 5-5 5", down: "m4 6 4 4 4-4", close: "m4 4 8 8M12 4l-8 8", check: "m3 8.500 3.200 3.200L13 4.800",
  search: "M7 11.500a4.500 4.500 0 1 0 0-9 4.500 4.500 0 0 0 0 9Zm3.300-1.200L14 14", bell: "M4 11V7a4 4 0 0 1 8 0v4l1.200 1.500H2.800zM6.800 14.500h2.400",
  menu: "M3 4.500h10M3 8h10M3 11.500h10", undo: "M6 3 3 6l3 3M3.200 6H9.500a3.500 3.500 0 0 1 0 7H6", redo: "m10 3 3 3-3 3M12.800 6H6.500a3.500 3.500 0 0 0 0 7H10",
  first: "M3.500 3v10M12.500 3 6 8l6.500 5z", last: "M12.500 3v10M3.500 3 10 8l-6.500 5z", play: "M4.500 2.700v10.600L13 8z", pause: "M5 3v10M11 3v10",
  sound: "M2.500 6v4h2.500l3.500 3V3L5 6zM11 5.700a3.200 3.200 0 0 1 0 4.600M12.700 3.800a6 6 0 0 1 0 8.400", muted: "M2.500 6v4h2.500l3.500 3V3L5 6zM11.200 6.200l3.400 3.600M14.600 6.200l-3.400 3.600",
  magnet: "M3.500 3v5a4.500 4.500 0 0 0 9 0V3h-3v5a1.500 1.500 0 0 1-3 0V3zM3.500 5.500h3M9.500 5.500h3", plus: "M8 3.500v9M3.500 8h9", split: "M8 2v12M5.500 5.500 3 8l2.500 2.500M10.500 5.500 13 8l-2.500 2.500",
  trash: "M3 4.500h10M6.500 4.500V3h3v1.500M4.500 4.500l.6 8.500h5.800l.6-8.500", warn: "M8 2.500 14 13H2zM8 6.500v3M8 11.200v.1",
};
const SOLID = new Set(["play"]);

export function icon(name) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("class", SOLID.has(name) ? "icon solid" : "icon");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

export function button(text, onclick, { icon: name, label, kind = "", ...props } = {}) {
  return el("button", { type: "button", class: [kind, name && !text ? "square" : ""].filter(Boolean).join(" "), onclick,
    ...(label ? { "aria-label": label, title: label } : {}), ...props }, name && icon(name), text && el("span", {}, text));
}

export function toggle(text, checked, onchange, props = {}) {
  return el("label", { class: "switch" }, el("input", { type: "checkbox", role: "switch", checked, onchange: (e) => onchange(e.target.checked), ...props }), el("i"), el("span", {}, text));
}

// --- time ---

const two = (n) => String(n).padStart(2, "0");

/** A position in a recording: 1:04:09 or, with decimals, 1:04:09.35. */
export function clock(t, decimals = 0) {
  const unit = 10 ** decimals, all = Math.round(Math.max(0, t) * unit);
  const whole = Math.floor(all / unit), text = `${Math.floor(whole / 3600)}:${two(Math.floor(whole / 60) % 60)}:${two(whole % 60)}`;
  return decimals ? `${text}.${String(all % unit).padStart(decimals, "0")}` : text;
}

/** How long something lasts: 4:39 or 1:04:00. */
export function length(seconds) {
  const t = Math.round(seconds), h = Math.floor(t / 3600);
  return h ? `${h}:${two(Math.floor(t / 60) % 60)}:${two(t % 60)}` : `${Math.floor(t / 60)}:${two(t % 60)}`;
}

export function parseClock(text) {
  const parts = text.trim().split(":");
  if (!parts.length || parts.length > 3 || parts.some((p) => !/^\d+(\.\d+)?$/.test(p))) return null;
  return parts.reduce((s, p) => s * 60 + Number(p), 0);
}

export function day(seconds) {
  const date = new Date(seconds * 1000), now = new Date();
  return date.toLocaleDateString("en-US", { month: "short", day: "numeric", ...(date.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }) });
}

// --- talking to the scanner ---

export async function call(path, method = "GET", body) {
  const options = { method, headers: {} };
  if (method !== "GET") options.headers["X-ComCut"] = "1";
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const reply = await fetch(`api/${path}`, options);
  const data = await reply.json();
  if (reply.status === 401 && path !== "session") dispatchEvent(new Event("signedout"));
  if (!reply.ok) throw new Error(data.error || `Error ${reply.status}`);
  return data;
}

export const store = {
  get(key, fallback = null) { try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; } },
  set(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* storage is blocked */ } },
};

// --- messages ---

let timer;
export function toast(text, problem = false) {
  const box = $("toast");
  box.textContent = text;
  box.className = problem ? "on problem" : "on";
  clearTimeout(timer);
  timer = setTimeout(() => { box.className = ""; }, problem ? 7000 : 3000);
}

/** A question in front of everything else. Resolves to true only if the action was chosen. */
export function ask({ title, body, action, cancel = "Cancel", danger = false }) {
  return new Promise((resolve) => {
    const box = el("dialog", { class: danger ? "glass danger" : "glass", "aria-labelledby": "ask" },
      el("form", { method: "dialog" },
        el("h2", { id: "ask" }, danger && icon("warn"), title),
        el("div", { class: "body" }, [].concat(body).map((b) => (typeof b === "string" ? el("p", {}, b) : b))),
        el("div", { class: "buttons" },
          cancel && el("button", { value: "", autofocus: true }, cancel),
          action && el("button", { value: "yes", class: danger ? "danger" : "main" }, action))));
    box.addEventListener("close", () => { box.remove(); resolve(box.returnValue === "yes"); });
    box.addEventListener("click", (e) => { if (e.target === box) box.close(""); });
    document.body.append(box);
    box.showModal();
  });
}

let shut = null; // closes the open menu

/** A menu at a spot. Items: { text, key, work, disabled, checked } or null for a line. Empty ones are left out. */
export function menu(x, y, items) {
  shut?.();
  const back = document.activeElement, list = items.filter((i) => i !== false && i !== undefined);
  const lines = list.filter((i, n) => i || (n && list[n - 1] && list.slice(n).some(Boolean))); // no lines at the ends, or two in a row
  const box = el("div", { class: "popover glass context", role: "menu" }, lines.map((i) => (i
    ? el("button", { type: "button", class: "item", role: i.checked === undefined ? "menuitem" : "menuitemcheckbox", "aria-checked": i.checked === undefined ? undefined : String(i.checked), disabled: i.disabled, onclick: () => { close(); i.work(); } },
      el("i", {}, i.checked && icon("check")), el("span", {}, i.text), i.key && el("small", {}, i.key))
    : el("hr"))));
  const close = () => {
    shut = null;
    box.remove();
    removeEventListener("pointerdown", outside, true);
    removeEventListener("keydown", key, true);
    for (const name of ["wheel", "resize", "blur", "hashchange"]) removeEventListener(name, close);
    if (back?.isConnected) back.focus({ preventScroll: true });
  };
  const outside = (e) => { if (!box.contains(e.target)) close(); };
  const key = (e) => {
    const all = [...box.querySelectorAll("button:not(:disabled)")], at = all.indexOf(document.activeElement);
    const go = { ArrowDown: at + 1, ArrowUp: at < 0 ? -1 : at - 1, Home: 0, End: -1 }[e.key];
    if (e.key === "Escape" || e.key === "Tab") close();
    else if (go !== undefined) all.at(go % all.length)?.focus();
    else if (e.key !== "Enter" && e.key !== " ") return;
    else if (at >= 0) return;
    e.preventDefault();
    e.stopPropagation();
  };
  box.addEventListener("contextmenu", (e) => e.preventDefault());
  document.body.append(box);
  box.style.left = `${Math.max(8, Math.min(x, innerWidth - box.offsetWidth - 8))}px`;
  box.style.top = `${Math.max(8, y + box.offsetHeight + 8 > innerHeight ? y - box.offsetHeight : y)}px`;
  box.tabIndex = -1;
  box.focus({ preventScroll: true });
  addEventListener("pointerdown", outside, true);
  addEventListener("keydown", key, true);
  for (const name of ["wheel", "resize", "blur", "hashchange"]) addEventListener(name, close);
  shut = close;
}

/** Labeled fields: { name, label, type, value, autocomplete } or, to choose from, { name, label, value, options }. */
export function inputs(list) {
  const made = list.map(({ name, label, options, value = "", ...props }) => {
    const field = options ? el("select", { name }, Object.entries(options).map(([v, text]) => el("option", { value: v }, text))) : el("input", { type: "text", name, required: true, ...props });
    field.value = value;
    return { name, field, node: el("label", { class: "field" }, el("span", {}, label), field) };
  });
  return { nodes: made.map((m) => m.node), values: () => Object.fromEntries(made.map((m) => [m.name, m.field.value])), first: () => made[0].field, last: () => made.at(-1).field };
}

/** A form in front of everything else. It stays until it was accepted or canceled. Resolves to whether it was accepted. */
export function form({ title, text, fields, action, send }) {
  return new Promise((resolve) => {
    const made = inputs(fields), problem = el("p", { class: "error", role: "alert" }), go = el("button", { class: "main" }, action);
    let accepted = false;
    const box = el("dialog", { class: "glass", "aria-labelledby": "form" }, el("form", { onsubmit: async (e) => {
      e.preventDefault();
      go.disabled = true;
      problem.textContent = "";
      try { await send(made.values()); accepted = true; box.close(); } catch (x) { problem.textContent = x.message; go.disabled = false; }
    } }, el("h2", { id: "form" }, title), el("div", { class: "body" }, text && el("p", {}, text), made.nodes, problem),
    el("div", { class: "buttons" }, button("Cancel", () => box.close()), go)));
    box.addEventListener("close", () => { box.remove(); resolve(accepted); });
    document.body.append(box);
    box.showModal();
    made.first().focus();
  });
}

/** Replace everything inside a node. */
export function fillIn(node, ...children) {
  node.replaceChildren(...children.flat(3).filter((c) => c !== null && c !== undefined && c !== false && c !== ""));
}

/** A button that opens a small panel below itself. */
export function popover(trigger, fill, label) {
  let panel = null;
  const close = () => {
    panel?.remove();
    panel = null;
    trigger.setAttribute("aria-expanded", "false");
    removeEventListener("pointerdown", outside, true);
    removeEventListener("keydown", escape, true);
  };
  const outside = (e) => { if (!panel.contains(e.target) && !trigger.contains(e.target)) close(); };
  const escape = (e) => { if (e.key === "Escape") { e.stopPropagation(); close(); trigger.focus(); } };
  const open = () => {
    panel = el("div", { class: "popover glass", role: "dialog", "aria-label": label }, el("div", { class: "scroll" }, fill(close)));
    document.body.append(panel);
    const at = trigger.getBoundingClientRect();
    panel.style.top = `${$("bar").getBoundingClientRect().bottom + 6}px`;
    panel.style.right = `${Math.max(8, innerWidth - at.right)}px`;
    trigger.setAttribute("aria-expanded", "true");
    addEventListener("pointerdown", outside, true);
    addEventListener("keydown", escape, true);
    panel.querySelector("button, a, input")?.focus({ preventScroll: true });
  };
  trigger.setAttribute("aria-haspopup", "dialog");
  trigger.setAttribute("aria-expanded", "false");
  trigger.addEventListener("click", () => (panel ? close() : open()));
  return { redraw() { if (panel) fillIn(panel.firstChild, fill(close)); } };
}
