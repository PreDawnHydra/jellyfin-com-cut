"use strict";

const $ = (id) => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";
let open = null; // the recording on screen, with the edited breaks in open.edit
let listing = [];

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k === "class") node.className = v;
    else if (k in node) node[k] = v;
    else node.setAttribute(k, v);
  }
  node.append(...children.filter((c) => c));
  return node;
}

function shape(tag, props, parent) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(props)) node.setAttribute(k, v);
  parent.append(node);
  return node;
}

function clock(t, tenths = false) {
  t = Math.max(0, tenths ? Math.round(t * 10) / 10 : Math.round(t));
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60);
  const s = tenths ? (t % 60).toFixed(1).padStart(4, "0") : String(Math.floor(t % 60)).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

function span(seconds) {
  return seconds < 90 ? `${Math.round(seconds)} s` : `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`;
}

async function call(path, method = "GET", body) {
  const options = { method, headers: {} };
  if (method !== "GET") options.headers["X-ComCut"] = "1";
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const reply = await fetch(path, options);
  const data = await reply.json();
  if (!reply.ok) throw new Error(data.error || `error ${reply.status}`);
  return data;
}

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 4000);
}

// --- the list ---

function describe(r) {
  if (r.status === "waiting") return "Waiting to be analysed";
  if (r.status === "failed") return "Could not be analysed";
  const found = r.breaks ? `${r.breaks} ${r.breaks === 1 ? "break" : "breaks"}, ${span(r.seconds)}` : "No breaks found";
  if (r.corrected) return `${found} · checked by you`;
  return r.doubtful ? `${found} · ${r.doubtful} doubtful` : found;
}

async function refresh() {
  try {
    const [status, rows] = await Promise.all([call("api/status"), call("api/recordings")]);
    if (!status.folder_ok) $("status").textContent = status.folder_problem || "The recordings folder cannot be read at the moment.";
    else if (status.current) $("status").textContent = `Analysing ${status.current.path.split("/").pop()}${status.waiting > 1 ? `, ${status.waiting - 1} more waiting` : ""}`;
    else $("status").textContent = rows.length ? "Up to date" : "No recordings yet. Finished recordings appear here by themselves.";
    if (JSON.stringify(rows) !== JSON.stringify(listing)) {
      const before = open && listing.find((r) => r.id === open.id);
      const after = open && rows.find((r) => r.id === open.id);
      listing = rows;
      drawList();
      if (after && !open.dirty && JSON.stringify(before) !== JSON.stringify(after)) await show(open.id);
    }
    drawNotices(status.notices); // after the list: its buttons lead there
  } catch {
    $("status").textContent = "Com-Cut is not answering. Trying again.";
  }
}

// A notice that was put away stays away for a month in this browser.
const month = 30 * 86400e3;
function putAway() {
  try {
    return Object.fromEntries(Object.entries(JSON.parse(localStorage.getItem("notices")) || {}).filter(([, t]) => Date.now() - t < month));
  } catch {
    return {};
  }
}

let noticed = "";
function drawNotices(all) {
  const away = putAway();
  const notices = all.filter((n) => !(n.key in away));
  if (JSON.stringify(notices) === noticed) return;
  noticed = JSON.stringify(notices);
  $("notices").hidden = !notices.length;
  $("notices").replaceChildren(...notices.map((n) => {
    const known = n.recordings.find((id) => listing.some((r) => r.id === id));
    return el("li", { class: n.kind === "lengths" ? "good" : "" }, el("span", {}, n.text),
      known && el("button", { type: "button", onclick: () => pick(known) }, "Check"),
      el("button", { type: "button", onclick: () => {
        try { localStorage.setItem("notices", JSON.stringify({ ...putAway(), [n.key]: Date.now() })); } catch { return toast("This browser does not allow storing that."); }
        drawNotices(all);
      } }, "Got it"));
  }));
}

function drawList() {
  const groups = new Map();
  for (const r of listing) groups.set(r.series, [...(groups.get(r.series) || []), r]);
  const held = document.activeElement?.dataset?.id;
  $("list").replaceChildren(...[...groups].flatMap(([series, rows]) => [
    el("h3", {}, series),
    ...rows.map((r) => {
      const b = el("button", { type: "button", onclick: () => pick(r.id) }, r.title, el("small", {}, describe(r)));
      b.dataset.id = r.id;
      b.setAttribute("aria-current", String(open?.id === r.id));
      return b;
    }),
  ]));
  if (held) $("list").querySelector(`[data-id="${held}"]`)?.focus();
}

function pick(id) {
  if (open?.dirty && !confirm("Leave without saving your changes?")) return;
  location.hash = id;
  show(id).catch((e) => toast(e.message));
}

// --- one recording ---

async function show(id) {
  const data = await call(`api/recordings/${id}`);
  const breaks = data.list.map((b) => ({ ...b, on: data.corrected || b.confidence >= data.min_confidence }));
  open = { ...data, edit: breaks, dirty: false };
  drawList();
  draw();
}

// What the pictures on either side of an edge should show.
const sides = {
  commercial: [["Before: the show", "After: commercials"], ["Before: commercials", "After: the show"]],
  before: [["", ""], ["Before: previous programme", "After: not the show yet"]],
  after: [["Before: the show is over", "After: next programme"], ["", ""]],
};
const label = { commercial: "Commercials", before: "Previous programme", after: "Next programme" };

function draw() {
  const r = open;
  if (r.status === "failed") {
    $("main").replaceChildren(el("h2", {}, r.title), el("p", {}, `This recording could not be analysed: ${r.error}`), rescanButton("Try again"));
    return;
  }
  if (r.status === "waiting" && !r.automatic.length) {
    $("main").replaceChildren(el("h2", {}, r.title), el("p", { class: "soft" }, "Waiting to be analysed. This page updates by itself."));
    return;
  }
  const off = r.edit.filter((b) => b.on).reduce((s, b) => s + b.end - b.start, 0);
  const save = el("button", { type: "button", class: "main", onclick: store, disabled: !r.dirty && r.corrected }, r.dirty ? "Save changes" : r.corrected ? "Saved" : "Looks right");
  $("main").replaceChildren(
    el("div", { class: "top" },
      el("div", {}, el("h2", {}, r.title), el("p", { class: "soft" }, `${clock(r.duration)} recorded, ${span(off)} skipped`)),
      el("div", { class: "actions" }, save,
        el("button", { type: "button", onclick: add }, "Add a break"),
        r.corrected ? el("button", { type: "button", onclick: undo }, "Use the automatic result") : rescanButton("Analyse again"))),
    timeline(),
    legend(),
    ...(r.edit.length ? r.edit.map(card) : [el("p", { class: "empty" }, "No commercials were found in this recording.")]),
  );
}

function rescanButton(text) {
  return el("button", { type: "button", onclick: () => act(async () => {
    await call(`api/recordings/${open.id}/rescan`, "POST", { decode: true });
    toast("Added to the queue");
  }) }, text);
}

function colour(b) {
  return !b.on ? "var(--doubt)" : b.kind === "commercial" ? "var(--ad)" : "var(--edge)";
}

function timeline() {
  const r = open, W = 1000, total = r.duration || 1, x = (t) => (t / total) * W;
  const box = el("div", { class: "timeline" });
  const svg = shape("svg", { viewBox: `0 0 ${W} 92`, preserveAspectRatio: "none", role: "img", "aria-label": `${r.edit.length} marked parts` }, box);
  shape("rect", { x: 0, y: 4, width: W, height: 34, fill: "var(--show)" }, svg);
  r.edit.forEach((b, i) => {
    const bar = shape("rect", { x: x(b.start), y: 4, width: Math.max(x(b.end) - x(b.start), 1.5), height: 34, fill: colour(b), style: "cursor:pointer" }, svg);
    shape("title", {}, bar).textContent = `${b.on ? label[b.kind] : "Doubtful, not skipped"}: ${clock(b.start)} to ${clock(b.end)}`;
    bar.addEventListener("click", () => $(`break-${i}`)?.scrollIntoView({ behavior: "smooth", block: "center" }));
  });
  for (const [a, b] of r.gaps || []) {
    const gap = shape("rect", { x: x(a), y: 4, width: Math.max(x(b) - x(a), 1), height: 34, fill: "var(--bg)", opacity: 0.75 }, svg);
    shape("title", {}, gap).textContent = `No reception: ${clock(a)} to ${clock(b)}`;
  }
  if (r.curve?.length) {
    const y = (v) => 68 - Math.max(-1, Math.min(1, v / 0.4)) * 20;
    const points = r.curve.map((v, i) => `${x((i + 0.5) * r.step).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
    shape("line", { x1: 0, x2: W, y1: 68, y2: 68, stroke: "var(--line)", "vector-effect": "non-scaling-stroke" }, svg);
    shape("polyline", { points, fill: "none", stroke: "var(--soft)", "stroke-width": 1, "vector-effect": "non-scaling-stroke" }, svg);
  }
  return box;
}

function legend() {
  const key = (c, text) => { const i = el("i"); i.style.background = c; return el("span", {}, i, text); };
  const parts = [key("var(--show)", "Show"), key("var(--ad)", "Commercials")];
  if (open.edit.some((b) => b.kind !== "commercial")) parts.push(key("var(--edge)", "Other programme"));
  if (open.edit.some((b) => !b.on)) parts.push(key("var(--doubt)", "Doubtful, not skipped"));
  parts.push(el("span", {}, "The line shows the evidence: high means show, low means commercials."));
  return el("div", { class: "legend" }, ...parts);
}

function card(b, i) {
  const node = el("section", { class: b.on ? "break" : "break off", id: `break-${i}` });
  const sure = b.reasons.includes("set by you") ? "" : ` · ${Math.round(b.confidence * 100)}% sure`;
  node.append(
    el("div", { class: "head" },
      el("span", {}, el("strong", {}, `${clock(b.start)} to ${clock(b.end)}`), ` · ${label[b.kind]}, ${span(b.end - b.start)}${sure}`),
      el("span", { class: "actions" },
        el("button", { type: "button", onclick: () => change(() => { b.on = !b.on; }) }, b.on ? "Don't skip this" : "Skip this"))),
    el("p", { class: "why" }, b.reasons.length ? sentence(b.reasons) : "Little to go on."),
    el("div", { class: "edges" },
      b.start > 0.5 ? edge(b, "start") : null,
      b.end < open.duration - 0.5 ? edge(b, "end") : null));
  return node;
}

function sentence(reasons) {
  const text = reasons.join(", ");
  return `${text[0].toUpperCase()}${text.slice(1)}.`;
}

function edge(b, side) {
  const t = b[side], first = side === "start";
  const [left, right] = sides[b.kind][first ? 0 : 1];
  const shot = (at, text) => {
    const time = Math.max(0, Math.min(at, open.duration - 0.2));
    const img = el("img", { loading: "lazy", alt: `Picture at ${clock(time, true)}`, src: `api/recordings/${open.id}/frame?t=${time.toFixed(2)}` });
    img.addEventListener("error", () => { img.removeAttribute("src"); img.alt = "No picture here"; });
    return el("figure", {}, img, el("figcaption", {}, text));
  };
  const move = (to) => change(() => {
    const low = first ? 0 : b.start + 1, high = first ? b.end - 1 : open.duration;
    b[side] = Math.round(Math.max(low, Math.min(high, to)) * 1000) / 1000;
    b.reasons = ["set by you"];
    b.on = true;
  });
  const jump = (way) => {
    const points = (open.junctions || []).map((j) => (first ? j[0] : j[1])).filter((p) => (way > 0 ? p > t + 0.05 : p < t - 0.05));
    if (!points.length) return toast("There is no cut point in that direction");
    return move(way > 0 ? Math.min(...points) : Math.max(...points));
  };
  const nudge = (d) => el("button", { type: "button", onclick: () => move(t + d) }, `${d > 0 ? "+" : "−"}${Math.abs(d)} s`);
  return el("div", { class: "edge" },
    el("div", { class: "shots" },
      shot(t - 0.6, left),
      shot(t + 0.6, right)),
    el("div", { class: "nudge" },
      el("b", {}, `${first ? "Starts" : "Ends"} ${clock(t, true)}`),
      el("button", { type: "button", onclick: () => jump(-1) }, "Previous cut"), nudge(-1), nudge(-0.1), nudge(0.1), nudge(1),
      el("button", { type: "button", onclick: () => jump(1) }, "Next cut")));
}

function change(edit) {
  edit();
  open.edit.sort((a, b) => a.start - b.start);
  open.dirty = true;
  const y = scrollY;
  draw();
  scrollTo(0, y);
}

function add() {
  const text = prompt("Where does the break start? Minutes and seconds, for example 12:30");
  if (!text) return;
  const parts = text.trim().split(":").map(Number);
  const t = parts.reduce((s, p) => s * 60 + p, 0);
  if (parts.some((p) => !Number.isFinite(p) || p < 0) || t >= open.duration - 1) return toast("That is not a time in this recording");
  change(() => open.edit.push({ start: t, end: Math.min(t + 60, open.duration), kind: "commercial", confidence: 1, spots: [], reasons: ["set by you"], on: true }));
  $(`break-${open.edit.findIndex((b) => b.start === t)}`)?.scrollIntoView({ block: "center" });
}

async function act(work) {
  try { await work(); await refresh(); } catch (e) { toast(e.message); }
}

const store = () => act(async () => {
  await call(`api/recordings/${open.id}/breaks`, "PUT", open.edit.filter((b) => b.on).map(({ start, end, kind }) => ({ start, end, kind })));
  toast("Saved");
  await show(open.id);
});

const undo = () => act(async () => {
  if (!confirm("Discard your corrections and use the automatic result?")) return;
  await call(`api/recordings/${open.id}/breaks`, "DELETE");
  await show(open.id);
});

addEventListener("beforeunload", (e) => { if (open?.dirty) e.preventDefault(); });
addEventListener("hashchange", () => { const id = Number(location.hash.slice(1)); if (id && id !== open?.id) show(id).catch((e) => toast(e.message)); });

refresh().then(() => { const id = Number(location.hash.slice(1)); if (id) show(id).catch(() => {}); });
setInterval(refresh, 5000);
