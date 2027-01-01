// The library: recordings by category, show and season.

import { day, el, fillIn, icon, length, store } from "./kit.js";

const ORDER = ["Shows", "Movies", "Sports", "News", "Kids", "Other"];
const grouped = (list, key) => {
  const groups = new Map();
  for (const item of list) groups.set(key(item), [...(groups.get(key(item)) ?? []), item]);
  return groups;
};
const two = (n) => String(n).padStart(2, "0");

export function stateOf(r) {
  if (["queued", "writing", "verifying"].includes(r.edit?.state)) return "deleting";
  if (r.edit?.state === "failed") return "undeleted";
  if (r.status === "failed") return "failed";
  if (r.analyzing) return "analyzing";
  if (r.status === "waiting") return "queued";
  if (r.edited) return "deleted";
  if (r.corrected) return "reviewed";
  return r.doubtful ? "low" : "review";
}

const STATE = {
  deleting: "Deleting breaks", undeleted: "Deletion failed", failed: "Analysis failed", analyzing: "Analyzing", queued: "Queued",
  deleted: "Breaks deleted", reviewed: "Reviewed", low: "Low confidence", review: "Needs review",
};

export function chip(r) {
  const state = stateOf(r);
  return el("span", { class: `chip ${state}` }, state === "reviewed" || state === "deleted" ? icon("check") : el("i"), STATE[state]);
}

const FILTERS = {
  review: ["Needs review", (r) => ["low", "review"].includes(stateOf(r))],
  low: ["Low confidence", (r) => stateOf(r) === "low"],
  reviewed: ["Reviewed", (r) => ["reviewed", "deleted"].includes(stateOf(r))],
  queued: ["Queued", (r) => ["queued", "analyzing", "deleting"].includes(stateOf(r))],
  failed: ["Failed", (r) => ["failed", "undeleted"].includes(stateOf(r))],
};

/** What a recording is called below the heading of its show. */
export function nameOf(r) {
  if (r.name) return r.name;
  if (r.episode !== null) return `Episode ${r.episode}`;
  return r.category === "Shows" ? day(r.recorded) : r.show;
}

export function codeOf(r) { return r.episode === null ? "" : `S${two(r.season ?? 0)}E${two(r.episode)}`; }

export function bar(r) {
  const part = (t) => `${(t / r.duration) * 100}%`;
  return el("div", { class: "bar", "aria-hidden": "true" }, r.duration && r.marks.map(([a, b, kind, on]) => el("i", {
    class: `${kind === "commercial" ? "" : "other"} ${on ? "" : "off"}`, style: `left:${part(a)};width:${part(b - a)}` })));
}

export class Library {
  constructor(app, root) {
    this.app = app;
    this.pictures = new Map();
    this.sort = store.get("sort", "recent");
    this.search = el("input", { type: "search", placeholder: "Search", "aria-label": "Search recordings", oninput: () => this.go({ q: this.search.value }, true) });
    this.menu = el("div", { class: "scroll" });
    this.side = el("nav", { class: "side glass panel", "aria-label": "Categories" }, this.menu);
    this.title = el("h1");
    this.count = el("span", { class: "soft" });
    this.order = el("select", { "aria-label": "Sort by", onchange: () => { this.sort = this.order.value; store.set("sort", this.sort); this.draw(); } },
      el("option", { value: "recent" }, "Most recent"), el("option", { value: "name" }, "Name"));
    this.order.value = this.sort;
    this.body = el("div", { class: "rows" });
    root.replaceChildren(el("div", { class: "library" }, this.side, el("section", { class: "content glass panel" },
      el("header", {}, this.title, this.count, el("span", { class: "grow" }), el("label", { class: "search" }, icon("search"), this.search), this.order), this.body)));
  }

  close() {}

  /** Where the address says we are. */
  place() {
    const query = new URLSearchParams(location.hash.split("?")[1] || "");
    return { category: query.get("category"), show: query.get("show"), status: query.get("status"), q: query.get("q") || "" };
  }

  address(change) {
    const next = { ...this.place(), ...change }, query = new URLSearchParams(Object.entries(next).filter(([, v]) => v));
    return `#/library${query.size ? `?${query}` : ""}`;
  }

  go(change, quiet = false) {
    if (quiet) { history.replaceState(null, "", this.address(change)); this.draw(); } else location.hash = this.address(change);
  }

  update() {
    const text = JSON.stringify([this.app.recordings, this.app.status?.folder]);
    if (text === this.drawn) return;
    this.drawn = text;
    this.draw();
  }

  draw() {
    const all = this.app.recordings, at = this.place();
    if (this.search.value !== at.q) this.search.value = at.q;
    this.drawSide(all, at);
    const words = at.q.toLowerCase().split(/\s+/).filter(Boolean);
    const found = all.filter((r) => (!at.category || r.category === at.category) && (!at.show || r.show === at.show)
      && (!at.status || FILTERS[at.status]?.[1](r)) && words.every((w) => `${r.title} ${r.show} ${r.name}`.toLowerCase().includes(w)));
    this.title.textContent = at.show || at.category || (at.status ? FILTERS[at.status]?.[0] : "All recordings");
    this.count.textContent = String(found.length);
    const focus = document.activeElement?.closest?.("a.row")?.getAttribute("href");
    this.body.replaceChildren(...(found.length ? this.groups(found, at) : [this.empty(all)]));
    if (focus) this.body.querySelector(`a[href="${focus}"]`)?.focus({ preventScroll: true });
    this.app.backdrop(all.find((r) => r.still !== null));
  }

  drawSide(all, at) {
    const link = (text, count, change, active, kind = "") => el("a", { href: this.address(change), class: kind, "aria-current": active ? "page" : undefined }, el("span", {}, text), el("em", {}, String(count)));
    const categories = ORDER.filter((c) => all.some((r) => r.category === c));
    const shows = (c) => [...new Set(all.filter((r) => r.category === c).map((r) => r.show))].sort((a, b) => a.localeCompare(b));
    const clear = { category: null, show: null, status: null };
    fillIn(this.menu,
      el("h2", {}, "Library"),
      link("All recordings", all.length, clear, !at.category && !at.status),
      ...categories.flatMap((c) => [
        link(c, all.filter((r) => r.category === c).length, { ...clear, category: c }, at.category === c && !at.show),
        ...(c === "Shows" ? shows(c).map((s) => link(s, all.filter((r) => r.show === s && r.category === c).length, { ...clear, category: c, show: s }, at.show === s, "sub")) : []),
      ]),
      el("h2", {}, "Status"),
      ...Object.entries(FILTERS).map(([key, [text, fits]]) => [key, text, all.filter(fits).length])
        .filter(([key, , n]) => n || ["review", "reviewed"].includes(key) || at.status === key)
        .map(([key, text, n]) => link(text, n, { ...clear, status: key }, at.status === key)));
  }

  groups(found, at) {
    const newest = (rows) => Math.max(...rows.map((r) => r.recorded));
    const recent = (a, b) => b.recorded - a.recorded;
    const sorted = (groups) => (this.sort === "name" ? groups.sort((a, b) => a[0].localeCompare(b[0])) : groups.sort((a, b) => newest(b[1]) - newest(a[1])));
    const head = el("div", { class: "row head", "aria-hidden": "true" }, ...["Recording", "", "Breaks", "", "Commercials", "Length", "Recorded", "Status"].map((t) => el("span", {}, t)));
    const out = [];
    for (const category of ORDER) {
      const here = found.filter((r) => r.category === category);
      if (!here.length) continue;
      if (category !== "Shows") {
        out.push(el("section", {}, !at.category && el("h2", {}, category), here.sort(this.sort === "name" ? (a, b) => a.show.localeCompare(b.show) : recent).map((r) => this.row(r))));
        continue;
      }
      for (const [show, rows] of sorted([...grouped(here, (r) => r.show)])) {
        const seasons = [...grouped(rows, (r) => r.season)].sort((a, b) => (b[0] ?? -1) - (a[0] ?? -1));
        out.push(el("section", {}, !at.show && el("h2", {}, el("a", { href: this.address({ category: "Shows", show, status: at.status }) }, show)),
          ...seasons.flatMap(([season, list]) => [season !== null && el("h3", {}, season ? `Season ${season}` : "Specials"),
            ...list.sort((a, b) => (this.sort === "name" ? (a.episode ?? 0) - (b.episode ?? 0) : (b.episode ?? 0) - (a.episode ?? 0) || recent(a, b))).map((r) => this.row(r))])));
      }
    }
    return [head, ...out];
  }

  row(r) {
    const done = r.status === "done" || r.corrected;
    return el("a", { class: "row", href: `#/recording/${r.id}` }, this.picture(r),
      el("span", { class: "name" }, el("b", {}, nameOf(r)), el("small", {}, [codeOf(r), el("span", { class: "narrow" }, [r.duration && length(r.duration), nameOf(r) !== day(r.recorded) && day(r.recorded)].filter(Boolean).join(" · "))])),
      el("span", { class: "number" }, done && !r.edited ? String(r.breaks) : "–"), bar(r),
      el("span", { class: "number" }, done && !r.edited ? length(r.seconds) : "–"),
      el("span", { class: "number" }, r.duration ? length(r.duration) : "–"), el("span", { class: "date" }, day(r.recorded)), chip(r));
  }

  picture(r) {
    if (r.still === null) return el("span", { class: "picture" });
    const key = `${r.id} ${r.still} ${r.duration}`;
    if (!this.pictures.has(key)) {
      this.pictures.set(key, el("img", { class: "picture", alt: "", loading: "lazy", src: `api/recordings/${r.id}/frame?t=${r.still}&v=${Math.round(r.recorded)}`, onerror: (e) => e.target.classList.add("none") }));
    }
    return this.pictures.get(key);
  }

  empty(all) {
    if (!all.length) {
      return el("div", { class: "empty" }, el("h2", {}, "No recordings"), el("p", {}, `Finished recordings in ${this.app.status?.folder ?? "the recordings folder"} are added automatically.`));
    }
    return el("div", { class: "empty" }, el("h2", {}, "No matching recordings"), el("p", {}, el("a", { href: "#/library" }, "Show all recordings")));
  }
}
