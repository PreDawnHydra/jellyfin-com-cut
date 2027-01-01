// The editor: watch a recording, check its breaks, correct them, and delete them from the file.

import { ask, button, call, clock, el, fillIn, icon, length, menu, parseClock, store, toast, toggle } from "./kit.js";
import { chip, codeOf, nameOf } from "./library.js";
import { Player } from "./player.js";
import { Timeline } from "./timeline.js";

const MANUAL = "Source: Manual";
const KIND = { commercial: "Commercial", before: "Previous program", after: "Next program" };
const FRAME = 1001 / 30000;
const round = (t) => Math.round(t * 1000) / 1000;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
let uid = 0;

export class Editor {
  constructor(app, root, id) {
    this.app = app;
    this.root = root;
    this.id = id;
    this.simple = matchMedia("(max-width: 860px)").matches;
    this.keys = (e) => this.key(e);
    addEventListener("keydown", this.keys);
  }

  // --- opening ---

  async open() {
    const data = await call(`recordings/${this.id}`);
    if (this.closed) return;
    this.record = data;
    this.state = this.signature(data);
    this.load(data);
    this.build();
  }

  signature(r) { return JSON.stringify([r.status, r.duration, r.recorded, r.corrected, r.edited, r.edit?.state, r.analyzing]); }

  load(data) {
    // A reviewed break that still is what was detected keeps its detection details.
    const close = (a, b) => Math.abs(a.start - b.start) < 0.05 && Math.abs(a.end - b.end) < 0.05;
    const breaks = data.list.map((b) => {
      const source = data.corrected ? data.automatic.find((a) => close(a, b)) : b;
      return { start: b.start, end: b.end, kind: b.kind, confidence: source?.confidence ?? null, reasons: source?.reasons ?? [MANUAL], on: data.corrected || b.confidence >= data.min_confidence };
    });
    if (data.corrected && !data.edited) { // what was detected but is not skipped stays visible
      for (const a of data.automatic) if (!breaks.some((b) => b.start < a.end && b.end > a.start)) breaks.push({ ...a, on: false });
    }
    this.breaks = breaks.sort((a, b) => a.start - b.start).map((b) => ({ uid: ++uid, start: b.start, end: b.end, kind: b.kind, confidence: b.confidence, reasons: b.reasons, on: b.on }));
    this.past = [];
    this.future = [];
    this.saved = this.content();
    this.selected = (this.breaks.find((b) => b.kind === "commercial") ?? this.breaks[0])?.uid ?? null;
  }

  content() { return JSON.stringify(this.breaks.filter((b) => b.on).map((b) => [b.start, b.end, b.kind])); }
  get dirty() { return Boolean(this.breaks) && this.content() !== this.saved; }
  get busy() { return ["queued", "writing", "verifying"].includes(this.record?.edit?.state); }
  get locked() { return this.busy || !this.app.may("editor"); }
  get choice() { return this.breaks.find((b) => b.uid === this.selected); }

  /** Called whenever the list of recordings was fetched again. */
  async update() {
    const now = this.app.recordings.find((r) => r.id === this.id);
    if (!this.record) return;
    if (!now) { if (this.app.recordings.length) { toast("The recording is no longer available.", true); location.hash = "#/library"; } return; }
    const state = this.signature(now);
    if (state === this.state || this.dirty) return;
    const was = this.record;
    this.state = state;
    const data = await call(`recordings/${this.id}`);
    if (this.closed) return;
    if (this.dirty) { this.state = null; return; } // edited meanwhile: that must not be overwritten
    const replaced = data.duration !== was.duration || data.recorded !== was.recorded || was.status !== data.status;
    if (was.edit && !data.edit && data.edited && data.recorded !== was.recorded) toast(`Breaks deleted. New length ${length(data.duration)}.`);
    this.record = data;
    const same = !replaced && this.content() === JSON.stringify(data.list.filter((b) => data.corrected || b.confidence >= data.min_confidence).map((b) => [b.start, b.end, b.kind]));
    if (same) this.saved = this.content(); else this.load(data); // after saving, what can be undone stays
    if (replaced || !this.line) this.build(); else this.draw();
  }

  close() {
    this.closed = true;
    removeEventListener("keydown", this.keys);
    clearTimeout(this.settle);
    this.player?.close();
    this.line?.close();
  }

  // --- the screen ---

  build() {
    const r = this.record, show = r.category === "Shows" ? r.show : null;
    this.app.crumbs([["Library", "#/library"], [r.category, `#/library?category=${encodeURIComponent(r.category)}`],
      show && [show, `#/library?category=Shows&show=${encodeURIComponent(show)}`], [[codeOf(r), nameOf(r)].filter(Boolean).join(" ")]].filter(Boolean));
    this.app.backdrop(r);
    this.player?.close();
    this.line?.close();
    this.player = this.line = null;
    if (!r.duration || (r.status === "failed" && !r.automatic.length)) return this.buildNotice();

    this.video = el("video", { playsInline: true, preload: "auto" });
    this.still = el("canvas", { class: "still", width: 640, height: 360 });
    this.screen = el("div", { class: "screen", onclick: () => this.playing() }, this.video, this.still, el("span", { class: "spinner", "aria-label": "Loading" }));
    this.now = el("output", { class: "now", "aria-label": "Position" });
    this.playButton = button("", () => this.playing(), { icon: "play", label: "Play", kind: "play" });
    const saved = store.get("volume", 1);
    this.volume = el("input", { type: "range", class: "volume", min: 0, max: 1, step: 0.05, value: saved, "aria-label": "Volume", oninput: () => this.setVolume(Number(this.volume.value)) });
    this.mute = button("", () => this.setVolume(this.video.volume ? 0 : this.loud || 1), { icon: "sound", label: "Mute", kind: "quiet" });
    this.skipSwitch = toggle("Skip breaks", store.get("skipping", true), (on) => { store.set("skipping", on); this.player.setSkipping(on); });
    this.list = el("ol", { class: "breaks" });
    this.total = el("span", { class: "soft" });
    this.info = el("div", { class: "scroll" });
    this.inspector = el("section", { class: "inspector glass panel", "aria-label": "Inspector" }, this.info);
    this.line = new Timeline({ simple: this.simple });
    this.root.replaceChildren(el("div", { class: this.simple ? "editor simple" : "editor" },
      el("section", { class: "side glass panel", "aria-label": "Breaks" }, el("header", {}, el("h2", {}, "Breaks"), this.total), this.list,
        !this.simple && button("Add break", () => this.add(), { icon: "plus", disabled: !this.app.may("editor") })),
      el("section", { class: "viewer glass panel", "aria-label": "Viewer" }, this.screen,
        el("div", { class: "transport" }, this.now, el("div", { class: "keys" },
          button("", () => this.jump(-1), { icon: "first", label: "Previous edit point", kind: "quiet" }), button("", () => this.step(-1), { icon: "back", label: "Previous frame", kind: "quiet frame" }), this.playButton,
          button("", () => this.step(1), { icon: "next", label: "Next frame", kind: "quiet frame" }), button("", () => this.jump(1), { icon: "last", label: "Next edit point", kind: "quiet" })),
        el("div", { class: "options" }, this.mute, this.volume, this.skipSwitch))),
      this.inspector, this.line.node));
    this.undoButton = button("", () => this.undo(), { icon: "undo", label: "Undo", kind: "quiet" });
    this.redoButton = button("", () => this.redo(), { icon: "redo", label: "Redo", kind: "quiet" });
    this.tools = [button("Set start", () => this.setEdge("start")), button("Set end", () => this.setEdge("end")), button("Split", () => this.split()), button("Remove", () => this.remove())];
    this.line.tools.append(this.undoButton, this.redoButton, el("i", { class: "rule" }), ...this.tools);

    this.player = new Player(this.video);
    if (Player.supported) this.player.open(this.id, r.duration); else this.screen.append(el("p", { class: "overlay" }, "Video playback is not supported in this browser."));
    this.player.skipping = store.get("skipping", true);
    this.setVolume(saved);
    this.player.addEventListener("time", () => this.tick());
    this.player.addEventListener("picture", () => { this.still.hidden = true; });
    this.player.addEventListener("state", () => this.drawPlay());
    this.player.addEventListener("failed", () => toast("Video playback failed.", true));
    this.player.addEventListener("nothing", () => toast("Only breaks from here on. Turn off Skip breaks to play them."));
    this.line.addEventListener("seek", (e) => this.seek(e.detail.t, e.detail.done));
    this.line.addEventListener("select", (e) => this.select(e.detail));
    this.line.addEventListener("grab", () => { this.before = JSON.stringify(this.breaks); });
    this.line.addEventListener("edge", (e) => this.drag(e.detail));
    this.line.addEventListener("drop", (e) => this.drop(e.detail));
    this.line.addEventListener("sketch", (e) => this.sketch(e.detail));
    this.line.addEventListener("sketched", () => this.sketched());
    this.line.addEventListener("menu", ({ detail: { t, uid: id, x, y } }) => {
      this.player.pause();
      this.go(t);
      this.menu(x, y, this.breaks.find((b) => b.uid === id) ?? this.under(t));
    });
    this.screen.addEventListener("contextmenu", (e) => {
      if (this.simple || e.target.closest(".overlay")) return;
      e.preventDefault();
      this.player.pause();
      this.menu(e.clientX, e.clientY, this.under(this.position));
    });
    this.line.addEventListener("film", () => { if (!this.player.covered(this.position)) this.still.hidden = !this.line.paint(this.still, this.position); });
    this.line.open(r);
    this.position = 0;
    this.draw();
    this.go(Math.max(0, (this.choice?.start ?? 0) - 3));
  }

  buildNotice() {
    const r = this.record, failed = r.status === "failed";
    this.app.actions([]);
    this.root.replaceChildren(el("div", { class: "notice glass panel" }, el("h1", {}, failed ? "Analysis failed" : r.analyzing ? "Analyzing" : "Queued for analysis"),
      el("p", {}, failed ? r.error : "Breaks appear here when the analysis is complete."), failed && this.app.may("editor") && button("Analyze again", () => this.reanalyze(), { kind: "main" })));
  }

  // --- drawing ---

  draw() {
    this.line.locked = this.locked;
    this.line.set(this.named(), this.selected);
    this.player.setSkips(this.skips());
    this.drawList();
    this.drawInspector();
    this.drawActions();
    this.drawOverlay();
  }

  named() {
    let n = 0;
    for (const b of this.breaks) {
      b.number = b.kind === "commercial" ? ++n : null;
      b.label = b.number ? `Break ${b.number}` : KIND[b.kind];
    }
    return this.breaks;
  }

  /** What playback skips. A new break is played until its end was set: that is how its end is found. */
  skips() {
    const out = [];
    for (const b of this.breaks.filter((x) => x.on && !x.open)) {
      if (out.length && b.start - out.at(-1)[1] < 1) out.at(-1)[1] = Math.max(out.at(-1)[1], b.end);
      else out.push([b.start, b.end]);
    }
    return out;
  }

  drawList() {
    const on = this.breaks.filter((b) => b.on), low = this.record.min_confidence;
    this.total.textContent = on.length ? length(on.reduce((s, b) => s + b.end - b.start, 0)) : "";
    this.list.replaceChildren(...(this.breaks.length ? this.breaks.map((b) => {
      const state = b.on ? "" : b.confidence !== null && b.confidence < low ? "Low confidence" : "Not skipped";
      const main = el("button", { type: "button", "aria-current": b.uid === this.selected ? "true" : undefined, onclick: () => { this.select(b.uid); this.go(b.start); } },
        el("i", { class: `badge ${b.kind === "commercial" ? "" : "other"} ${b.on ? "" : "off"}` }, b.number ? String(b.number) : ""),
        el("span", {}, el("b", {}, clock(b.start)), el("small", {}, state || KIND[b.kind])), el("em", {}, length(b.end - b.start)));
      if (!this.simple) main.addEventListener("contextmenu", (e) => { e.preventDefault(); this.menu(e.clientX || main.getBoundingClientRect().right, e.clientY || main.getBoundingClientRect().top, b, false); });
      return el("li", {}, main, this.simple && toggle("", b.on, (v) => this.skip(b, v), { "aria-label": `Skip ${b.label}`, disabled: this.locked }));
    }) : [el("li", { class: "soft none" }, this.record.edited ? "Breaks deleted from this recording." : "No breaks")]));
    this.list.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest" });
  }

  drawInspector() {
    const b = this.choice, off = { disabled: this.locked };
    for (const [n, t] of this.tools.entries()) t.disabled = this.locked || !(n < 2 ? this.breaks.length : b);
    if (!b) return fillIn(this.info, el("h2", {}, "Inspector"), el("p", { class: "soft" }, this.breaks.length ? "No break selected" : "No breaks"), this.recording());
    const edge = (side, text) => {
      const field = el("input", { type: "text", value: clock(b[side], 2), ...off, spellcheck: false, autocomplete: "off", "aria-label": text,
        onchange: () => {
          const t = parseClock(field.value);
          if (t === null || t > this.record.duration) { toast("Invalid time.", true); field.value = clock(b[side], 2); return; }
          this.change(() => this.place(b, side, t));
          this.go(b[side]);
        } });
      const nudge = (by) => () => { this.change(() => this.place(b, side, b[side] + by)); this.go(b[side]); };
      const small = { ...off, kind: "small" };
      return [el("dt", {}, text), el("dd", { class: "edge" }, field, el("div", {},
        button("", () => this.cut(b, side, -1), { ...small, icon: "first", label: `${text}: previous cut` }), button("", nudge(-FRAME), { ...small, icon: "back", label: `${text}: one frame earlier` }),
        button("", nudge(FRAME), { ...small, icon: "next", label: `${text}: one frame later` }), button("", () => this.cut(b, side, 1), { ...small, icon: "last", label: `${text}: next cut` })))];
    };
    const facts = b.reasons.filter((r) => r !== MANUAL).map((r) => r.split(": "));
    const kind = el("select", { ...off, "aria-label": "Type", onchange: () => this.change(() => { b.kind = kind.value; }) }, Object.entries(KIND).map(([value, text]) => el("option", { value }, text)));
    kind.value = b.kind;
    this.length = el("dd", {}, length(b.end - b.start));
    return fillIn(this.info, el("h2", {}, b.label), el("dl", {}, el("dt", {}, "Type"), el("dd", {}, kind), edge("start", "Start"), edge("end", "End"),
      el("dt", {}, "Length"), this.length, el("dt", {}, "Confidence"), el("dd", {}, b.confidence === null ? "Manual" : `${Math.round(b.confidence * 100)}%`)),
    toggle("Skip in Jellyfin", b.on, (v) => this.skip(b, v), off), button("Preview cut", () => this.preview(b), { icon: "play" }),
    facts.length > 0 && [el("h3", {}, "Detection"), el("dl", { class: "facts" }, facts.map(([k, v]) => [el("dt", {}, k), el("dd", {}, (v ?? "").replace(/^(\d+) s$/, (_, s) => length(s)))]))], this.recording());
  }

  recording() {
    const r = this.record, row = (k, v) => [el("dt", {}, k), el("dd", {}, v)];
    return el("div", { class: "file" }, el("h3", {}, "Recording"), el("dl", { class: "facts" },
      row("Status", chip(r)), row("Length", length(r.duration)), row("Recorded", new Date(r.recorded * 1000).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" })),
      r.edited && row("Deleted", length(r.edited.seconds)), row("File", el("span", { class: "path", title: r.path }, r.path.split("/").pop()))));
  }

  drawActions() {
    const r = this.record, list = [];
    if (this.busy) return this.app.actions([]);
    this.undoButton.disabled = !this.past.length;
    this.redoButton.disabled = !this.future.length;
    if (this.saving) list.push(button("Saving", null, { kind: "main", disabled: true }));
    else if (this.dirty) {
      list.push(el("span", { class: "soft wide" }, "Unsaved changes"), button("Discard", () => this.discard(), { kind: "quiet" }), button("Save", () => this.save(), { kind: "main" }));
    } else {
      const some = this.breaks.some((b) => b.on);
      if (r.corrected && !r.edited) list.push(el("span", { class: "soft done wide" }, icon("check"), "Reviewed"));
      if (r.edited) list.push(el("span", { class: "soft done wide" }, icon("check"), "Breaks deleted"));
      if (r.corrected && some && !this.simple && this.app.may("admin")) list.push(button("Delete breaks", () => this.deleteBreaks(), { icon: "trash", kind: "risky" }));
      if (!r.corrected && r.status === "done" && this.app.may("editor")) list.push(button("Mark reviewed", () => this.save(), { kind: "main" }));
    }
    this.app.actions(list);
  }

  drawOverlay() {
    this.screen.querySelector(".overlay")?.remove();
    const edit = this.record.edit;
    if (!edit) return;
    const steps = { queued: "Queued", writing: "Writing new file", verifying: "Verifying new file" }, names = Object.keys(steps);
    this.screen.append(el("div", { class: "overlay", onclick: (e) => e.stopPropagation() }, edit.state === "failed"
      ? el("div", { class: "glass" }, el("h2", {}, "Breaks not deleted"), el("p", {}, edit.error), el("p", {}, "The recording is unchanged."),
        this.app.may("admin") && button("Dismiss", async () => { await this.act(() => call(`recordings/${this.id}/delete-breaks`, "DELETE")); }))
      : el("div", { class: "glass" }, el("h2", {}, "Deleting breaks"), el("ol", {}, names.map((n) => el("li", { class: n === edit.state ? "now" : names.indexOf(n) < names.indexOf(edit.state) ? "past" : "" }, steps[n]))),
        el("p", { class: "soft" }, "The original is replaced after verification."))));
  }

  // --- playing ---

  tick() {
    if (!this.player || this.scrubbing) return;
    const t = this.player.time;
    if (t !== this.position) {
      this.position = t;
      this.line.setTime(t, !this.player.paused);
      this.now.textContent = clock(t, 2);
    }
    this.screen.classList.toggle("loading", this.player.waiting && Player.supported);
  }

  drawPlay() {
    const on = !this.player.paused;
    this.playButton.replaceChildren(icon(on ? "pause" : "play"));
    this.playButton.title = on ? "Pause" : "Play";
    this.playButton.setAttribute("aria-label", this.playButton.title);
  }

  playing() { if (this.player.paused) this.player.play(); else this.player.pause(); }

  setVolume(v) {
    if (v) this.loud = v;
    this.video.volume = v;
    this.video.muted = !v;
    this.volume.value = v;
    store.set("volume", v);
    this.mute.replaceChildren(icon(v ? "sound" : "muted"));
  }

  /** While dragging, show what is there at once; fetch the exact picture when the pointer rests. */
  seek(t, done) {
    t = Math.max(0, Math.min(t, this.record.duration - 0.1));
    this.position = t;
    this.scrubbing = this.player.held = !done;
    this.line.setTime(t);
    this.now.textContent = clock(t, 2);
    clearTimeout(this.settle);
    if (!this.player.covered(t)) this.still.hidden = !this.line.paint(this.still, t);
    if (done || this.player.covered(t)) this.player.seek(t);
    else this.settle = setTimeout(() => this.player.seek(t), 160);
  }

  go(t) { this.seek(t, true); }

  step(frames) { this.player.pause(); this.go(this.position + frames * FRAME); }

  jump(way) {
    const points = [0, ...this.breaks.flatMap((b) => [b.start, b.end]), this.record.duration - 0.1];
    const next = way > 0 ? points.filter((p) => p > this.position + 0.1).sort((a, b) => a - b)[0] : points.filter((p) => p < this.position - 0.1).sort((a, b) => b - a)[0];
    if (next === undefined) return;
    this.go(next);
    this.line.setTime(next, true);
  }

  preview(b) {
    if (b.open) { b.open = false; this.draw(); }
    this.skipSwitch.querySelector("input").checked = true;
    this.player.setSkipping(true);
    this.go(b.start > 4 ? b.start - 4 : b.end);
    this.player.play();
  }

  // --- editing ---

  select(id) {
    if (id === this.selected) return;
    this.selected = id;
    for (const b of this.breaks) if (b.uid !== id) b.open = false;
    this.line.set(this.breaks, id);
    this.player.setSkips(this.skips());
    this.drawList();
    this.drawInspector();
  }

  change(work) {
    if (this.locked) return;
    const before = JSON.stringify(this.breaks);
    work();
    this.breaks.sort((a, b) => a.start - b.start);
    if (JSON.stringify(this.breaks) === before) return;
    this.past.push(before);
    this.future = [];
    this.draw();
  }

  /** Move an edge, but never over a neighbour or past the other edge. */
  place(b, side, t) {
    const others = this.breaks.filter((x) => x !== b && (x.on || !b.on));
    const low = side === "start" ? Math.max(0, ...others.filter((x) => x.end <= b.start + 0.01).map((x) => x.end)) : b.start + 0.5;
    const high = side === "start" ? b.end - 0.5 : Math.min(this.record.duration, ...others.filter((x) => x.start >= b.end - 0.01).map((x) => x.start));
    const to = round(Math.max(low, Math.min(high, t)));
    if (side === "end") b.open = false;
    if (to === b[side]) return;
    b[side] = to;
    b.confidence = null;
    b.reasons = [MANUAL];
    b.on = true;
  }

  drag({ uid: id, side, t }) {
    const b = this.breaks.find((x) => x.uid === id);
    this.place(b, side, t);
    this.line.set(this.breaks, this.selected);
    if (this.length) this.length.textContent = length(b.end - b.start);
    this.inspector.querySelectorAll(".edge input")[side === "start" ? 0 : 1].value = clock(b[side], 2);
    this.seek(b[side], false);
  }

  drop({ uid: id, side, moved }) {
    if (!moved) return;
    const before = this.before, b = this.breaks.find((x) => x.uid === id);
    if (JSON.stringify(this.breaks) !== before) { this.past.push(before); this.future = []; }
    this.draw();
    this.go(b[side]);
  }

  restore(from, to) {
    if (!from.length || this.locked) return;
    to.push(JSON.stringify(this.breaks));
    this.breaks = JSON.parse(from.pop());
    if (!this.choice) this.selected = this.breaks[0]?.uid ?? null;
    this.draw();
  }

  undo() { this.restore(this.past, this.future); }
  redo() { this.restore(this.future, this.past); }

  skip(b, on) { this.change(() => { b.on = on; }); }

  /** The break at a moment. */
  under(t) {
    const here = this.breaks.filter((b) => t >= b.start - 0.01 && t < b.end);
    return here.find((b) => b.on) ?? here[0];
  }

  /** Whether an edge of a break can be moved to a moment, with no other break in between. */
  reaches(b, side, t) {
    const [from, to] = side === "start" ? [t, b.start] : [b.end, t];
    return (side === "start" ? t <= b.end - 0.5 : t >= b.start + 0.5) && !this.breaks.some((x) => x !== b && x.on && x.start < to - 0.01 && x.end > from + 0.01);
  }

  /** The break whose start or end can be set here: the one at this moment, the selected one, or the nearest. */
  target(side, t) {
    const near = this.breaks.filter((b) => b.on).sort((a, b) => Math.abs(a[side] - t) - Math.abs(b[side] - t));
    return [this.under(t), this.choice, ...near].find((b) => b && this.reaches(b, side, t));
  }

  setEdge(side, b = this.target(side, this.position)) {
    if (!b) return toast(side === "start" ? "No break ends after the playhead." : "No break starts before the playhead.", true);
    this.select(b.uid);
    this.change(() => this.place(b, side, this.position));
  }

  cut(b, side, way) {
    const at = b[side], points = (this.record.junctions || []).map((j) => (side === "start" ? j[0] : j[1])).filter((p) => (way > 0 ? p > at + 0.05 : p < at - 0.05));
    if (!points.length) return toast("No more detected cuts in this direction.");
    this.change(() => this.place(b, side, way > 0 ? Math.min(...points) : Math.max(...points)));
    this.go(b[side]);
  }

  /** The free space around a moment, or nothing if a break is there. */
  space(t) {
    const on = this.breaks.filter((b) => b.on);
    if (on.some((b) => t >= b.start && t < b.end)) return null;
    return [Math.max(0, ...on.filter((b) => b.end <= t).map((b) => b.end)), Math.min(this.record.duration, ...on.filter((b) => b.start > t).map((b) => b.start))];
  }

  make(start, end) { return { uid: ++uid, start: round(start), end: round(end), kind: "commercial", confidence: null, reasons: [MANUAL], on: true }; }

  /** Put a new break among the others, in place of what was detected there but is not skipped. */
  insert(b) {
    this.breaks = [...this.breaks.filter((x) => x.on || x.end <= b.start || x.start >= b.end), b];
    this.selected = b.uid;
  }

  /** A new break starts at the playhead. Its end is a guess until it is set. */
  add() {
    const t = this.position, space = this.space(t);
    if (!space) return toast(`The playhead is inside ${this.under(t).label}.`, true);
    if (space[1] - t < 1) return toast("Not enough space for a break here.", true);
    const [from, to] = this.line.view, b = { ...this.make(t, Math.min(t + Math.max(5, Math.min(60, (to - from) * 0.3)), space[1])), open: true };
    this.change(() => { for (const x of this.breaks) x.open = false; this.insert(b); });
    this.line.setTime(t, true);
  }

  /** A new break while it is being drawn. */
  sketch({ from, to, first }) {
    if (first) {
      this.before = JSON.stringify(this.breaks);
      this.chosen = this.selected;
      this.free = this.space(from) ?? this.space(from - 0.01);
      this.others = this.breaks;
      this.drawn = this.make(from, from);
    }
    if (!this.free) return;
    const [low, high] = this.free, b = this.drawn, at = Math.max(low, Math.min(high, to));
    [b.start, b.end] = [round(Math.min(from, at)), round(Math.max(from, at))];
    this.breaks = this.others;
    this.insert(b);
    this.breaks.sort((x, y) => x.start - y.start);
    this.line.set(this.named(), b.uid);
    this.seek(at, false);
  }

  sketched() {
    const b = this.drawn;
    if (b.end - b.start >= 0.5) {
      this.past.push(this.before);
      this.future = [];
    } else {
      this.breaks = this.others;
      this.selected = this.chosen;
    }
    this.draw();
    this.go(this.position);
  }

  /** What can be done with a break, and at the playhead. */
  menu(x, y, b, here = true) {
    if (b) this.select(b.uid);
    const t = this.position, free = !this.locked, space = this.space(t), near = (side) => this.breaks.filter((o) => o.on && o !== b && this.reaches(o, side, t))[0];
    const before = near("end"), after = near("start");
    menu(x, y, b ? [
      here && free && { text: "Set start here", key: "I", disabled: !this.reaches(b, "start", t), work: () => this.setEdge("start", b) },
      here && free && { text: "Set end here", key: "O", disabled: !this.reaches(b, "end", t), work: () => this.setEdge("end", b) },
      here && free && { text: "Split here", key: "B", disabled: t < b.start + 0.5 || t > b.end - 0.5, work: () => this.split() },
      !here && { text: "Go to start", work: () => this.go(b.start) },
      !here && { text: "Go to end", work: () => this.go(b.end) },
      { text: "Preview cut", key: "P", work: () => this.preview(b) },
      null,
      free && { text: "Skip in Jellyfin", checked: b.on, work: () => this.skip(b, !b.on) },
      null,
      ...(free ? Object.entries(KIND).map(([kind, text]) => ({ text, checked: b.kind === kind, work: () => this.change(() => { b.kind = kind; }) })) : []),
      null,
      free && { text: "Remove", key: "Delete", disabled: !b.on && !b.reasons.includes(MANUAL), work: () => this.remove() },
    ] : [
      free && { text: "Add break here", key: "N", disabled: !space || space[1] - t < 1, work: () => this.add() },
      free && before && { text: `Set end of ${before.label} here`, work: () => this.setEdge("end", before) },
      free && after && { text: `Set start of ${after.label} here`, work: () => this.setEdge("start", after) },
      null,
      { text: "Play from here", key: "Space", work: () => this.player.play() },
    ]);
  }

  split() {
    const b = this.choice, t = round(this.position);
    if (!b || t < b.start + 0.5 || t > b.end - 0.5) return toast("Place the playhead inside the selected break.", true);
    this.change(() => {
      const rest = { ...b, uid: ++uid, start: t };
      b.end = t;
      this.breaks.push(rest);
      this.selected = rest.uid;
    });
  }

  /** A break that was detected stays in the list as not skipped; one that was added by hand goes away. */
  remove() {
    const b = this.choice;
    if (!b) return;
    if (!b.reasons.includes(MANUAL)) return this.skip(b, false);
    const at = this.breaks.indexOf(b);
    this.change(() => { this.breaks.splice(at, 1); this.selected = (this.breaks[at] ?? this.breaks[at - 1])?.uid ?? null; });
  }

  // --- saving ---

  async act(work) {
    try { await work(); await this.app.refresh(); return true; } catch (e) { toast(e.message, true); return false; }
  }

  async save() {
    if (this.saving) return;
    const changed = this.dirty, content = this.content();
    for (const b of this.breaks) b.open = false;
    this.saving = true;
    this.draw();
    const done = await this.act(async () => {
      await call(`recordings/${this.id}/breaks`, "PUT", this.breaks.filter((b) => b.on).map(({ start, end, kind }) => ({ start, end, kind })));
      this.saved = content;
      this.state = null; // what the scanner has now is to be read again, even if it was reviewed before
    });
    this.saving = false;
    if (this.closed) return;
    this.drawActions();
    if (done) toast(changed ? "Changes saved." : "Marked as reviewed.");
  }

  discard() {
    this.load(this.record);
    this.draw();
  }

  async reset() {
    if (!await ask({ title: "Reset to detected breaks?", body: "Your changes to this recording will be removed.", action: "Reset" })) return;
    await this.act(async () => {
      await call(`recordings/${this.id}/breaks`, "DELETE");
      this.saved = this.content();
      this.state = null;
    });
  }

  async reanalyze() {
    if (await this.act(() => call(`recordings/${this.id}/rescan`, "POST", { decode: true }))) toast("Added to the queue.");
  }

  async deleteBreaks() {
    const r = this.record, chosen = this.breaks.filter((b) => b.on), sum = (list) => list.reduce((s, b) => s + b.end - b.start, 0);
    if (r.obstacle) {
      return ask({ title: "Breaks cannot be deleted", cancel: "Close", body: [r.obstacle, /read-only/.test(r.obstacle) ? "Remove “:ro” from the recordings volume in the compose file, then recreate the container." : /permission/.test(r.obstacle) ? "Use the “user” and “cap_add” lines of the sample compose file, then recreate the container." : ""].filter(Boolean) });
    }
    const line = (text, list) => list.length > 0 && [el("dt", {}, text), el("dd", {}, length(sum(list)))], of = (k) => chosen.filter((b) => b.kind === k);
    const sure = await ask({ title: "Delete breaks from this recording?", danger: true, action: "Delete permanently", body: [
      el("p", {}, el("strong", {}, "This is a destructive action and cannot be undone."), " The following will be permanently removed from the file:"),
      el("dl", { class: "facts" }, el("dt", {}, "Current length"), el("dd", {}, length(r.duration)), line(plural(of("commercial").length, "commercial break"), of("commercial")), line("Previous program", of("before")), line("Next program", of("after")),
        el("dt", { class: "sum" }, "New length"), el("dd", { class: "sum" }, length(r.duration - sum(chosen)))),
      el("p", { class: "path soft" }, r.path.split("/").pop())] });
    if (!sure) return;
    this.player.pause();
    await this.act(() => call(`recordings/${this.id}/delete-breaks`, "POST", { breaks: r.list.map((b) => [b.start, b.end]) }));
  }

  // --- keyboard ---

  key(e) {
    if (!this.line || document.querySelector("dialog[open], .popover") || e.target.closest?.("input:not([type=range]):not([type=checkbox]), select, textarea")) return;
    const command = e.ctrlKey || e.metaKey, key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    const run = (work) => { e.preventDefault(); work(); };
    if (command) {
      if (key === "z") run(() => (e.shiftKey ? this.redo() : this.undo()));
      else if (key === "y") run(() => this.redo());
      else if (key === "s") run(() => { if (this.dirty) this.save(); });
      return;
    }
    if (e.altKey) return;
    if (e.target.type === "range" && key.startsWith("Arrow")) return;
    const actions = {
      " ": () => this.playing(), ArrowLeft: () => (e.shiftKey ? this.go(this.position - 1) : this.step(-1)), ArrowRight: () => (e.shiftKey ? this.go(this.position + 1) : this.step(1)),
      ArrowUp: () => this.jump(-1), ArrowDown: () => this.jump(1), i: () => this.setEdge("start"), o: () => this.setEdge("end"), b: () => this.split(), n: () => this.add(),
      Delete: () => this.remove(), Backspace: () => this.remove(), s: () => this.line.setSnap(!this.line.snap), p: () => this.choice && this.preview(this.choice),
      "+": () => this.zoom(1), "=": () => this.zoom(1), "-": () => this.zoom(-1), f: () => this.line.fit(), m: () => this.mute.click(),
    };
    if (e.target.closest?.("button, a, label") && (key === " " || key === "Enter")) return;
    if (actions[key] && !(this.simple && !" ArrowLeftArrowRight".includes(key))) run(actions[key]);
  }

  zoom(way) { this.line.zoomTo(Math.max(0, Math.min(1, this.line.zoom.value / 100 + way * 0.12)), this.position); }
}

export const SHORTCUTS = [["Space", "Play or pause"], ["← →", "Previous or next frame"], ["Shift ← →", "Back or forward 1 second"], ["↑ ↓", "Previous or next edit point"], ["I O", "Set start or end"],
  ["N", "Add break"], ["B", "Split"], ["Delete", "Remove"], ["P", "Preview cut"], ["S", "Snap"], ["Alt", "Drag without snapping"], ["+ −", "Zoom"], ["F", "Fit timeline"], ["Ctrl Z", "Undo"], ["Ctrl Shift Z", "Redo"], ["Ctrl S", "Save"]];
