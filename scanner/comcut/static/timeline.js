// The timeline: breaks, pictures, sound and detection signal over the length of a recording.

import { button, clock, el, length, store } from "./kit.js";

const TILE = 96, SNAP = 9, CLOSEST = 8; // pixels, pixels, seconds
const CLOSE = 1.5; // pixels per second from which the detected cuts can be told apart
const STEPS = [0.4, 1, 2, 5];
const TICKS = [1, 2, 5, 10, 30, 60, 120, 300, 600, 900, 1800, 3600];

export class Timeline extends EventTarget {
  constructor({ simple }) {
    super();
    this.simple = simple;
    this.snap = store.get("snap", true);
    this.pictures = new Map();
    this.queue = [];
    this.busy = 0;
    this.time = 0;
    this.build();
    this.watcher = new ResizeObserver(() => this.draw());
    this.watcher.observe(this.lanes);
  }

  emit(name, detail) { this.dispatchEvent(new CustomEvent(name, { detail })); }

  build() {
    const canvas = (name) => (this[name] = el("canvas", { class: `lane ${name}` }));
    this.blocks = el("div", { class: "lane blocks" });
    this.tints = el("div", { class: "tints" });
    this.cursor = el("div", { class: "cursor", role: "slider", tabIndex: 0, "aria-label": "Playhead" });
    this.hover = el("div", { class: "hover", hidden: true }, el("canvas", { width: 320, height: 180 }), el("span"));
    this.lanes = el("div", { class: "lanes" }, canvas("ruler"), this.blocks, canvas("video"), canvas("audio"), canvas("signal"), this.tints, this.cursor);
    this.map = el("div", { class: "map", hidden: this.simple }, el("div", { class: "marks" }), el("div", { class: "window" }));
    this.zoom = el("input", { type: "range", min: 0, max: 100, value: 0, "aria-label": "Zoom", oninput: () => this.zoomTo(this.zoom.value / 100, this.time) });
    this.snapButton = button("Snap", () => this.setSnap(!this.snap), { icon: "magnet", kind: "quiet", title: "Snap to breaks and detected cuts", "aria-pressed": String(this.snap) });
    const names = ["", "Breaks", "Video", "Audio", "Detection"].map((n) => el("span", {}, n));
    this.tools = el("div", { class: "tools" });
    this.node = el("section", { class: "timeline glass panel", "aria-label": "Timeline" },
      el("div", { class: "toolbar" }, this.tools, el("span", { class: "grow" }), this.snapButton,
        el("label", { class: "zoom" }, el("span", {}, "Zoom"), this.zoom), button("Fit", () => this.fit(), { kind: "quiet" })),
      el("div", { class: "tracks" }, el("div", { class: "names", "aria-hidden": "true" }, names), this.lanes), this.map, this.hover);
    this.lanes.addEventListener("pointerdown", (e) => this.press(e));
    this.lanes.addEventListener("pointermove", (e) => this.point(e));
    this.lanes.addEventListener("pointerleave", () => { this.hover.hidden = true; });
    this.lanes.addEventListener("dblclick", (e) => { const b = this.breakAt(e); if (b) this.emit("seek", { t: b.start, done: true }); });
    this.lanes.addEventListener("contextmenu", (e) => this.context(e));
    this.lanes.addEventListener("wheel", (e) => this.wheel(e), { passive: false });
    this.map.addEventListener("pointerdown", (e) => this.pan(e));
  }

  setSnap(on) {
    this.snap = on;
    store.set("snap", on);
    this.snapButton.setAttribute("aria-pressed", String(on));
  }

  open(record) {
    this.record = record;
    this.duration = record.duration;
    this.view = [0, this.duration];
    this.sound = this.film = this.filmPicture = null;
    this.pictures.clear();
    this.queue = [];
    this.zoom.value = 0;
    const id = record.id, here = () => this.record === record;
    if (record.sound) {
      fetch(`api/recordings/${id}/sound`).then((r) => (r.ok ? r.arrayBuffer() : null)).then((data) => {
        if (data && here()) { this.sound = new Uint8Array(data); this.draw(); }
      }).catch(() => {});
    }
    const film = async () => {
      if (!here() || !this.node.isConnected) return;
      try {
        const info = await (await fetch(`api/recordings/${id}/film`)).json();
        if (!here() || info.failed) return;
        if (!info.ready) return void setTimeout(film, 3000);
        const picture = new Image();
        picture.src = `api/recordings/${id}/${info.file}`;
        await picture.decode();
        if (here()) { this.film = info; this.filmPicture = picture; this.draw(); this.emit("film"); }
      } catch { setTimeout(film, 8000); }
    };
    film();
  }

  close() { this.record = null; this.queue = []; this.watcher.disconnect(); }

  set(breaks, selected) {
    this.breaks = breaks;
    this.selected = selected;
    this.draw();
  }

  setTime(t, follow = false) {
    this.time = t;
    if (follow && this.view && (t < this.view[0] || t > this.view[1])) {
      const span = this.view[1] - this.view[0];
      this.show(t - span * 0.1, span);
    }
    this.placeCursor();
  }

  // --- positions ---

  get width() { return this.lanes.clientWidth || 1; }
  get scale() { return this.width / (this.view[1] - this.view[0]); } // pixels per second
  x(t) { return (t - this.view[0]) * this.scale; }
  at(e) { return Math.max(0, Math.min(this.duration, this.view[0] + (e.clientX - this.lanes.getBoundingClientRect().left) / this.scale)); }

  show(from, span) {
    span = Math.max(Math.min(CLOSEST, this.duration), Math.min(span, this.duration));
    from = Math.max(0, Math.min(from, this.duration - span));
    this.view = [from, from + span];
    this.zoom.value = this.duration > CLOSEST ? (Math.log(this.duration / span) / Math.log(this.duration / CLOSEST)) * 100 : 0;
    this.draw();
  }

  zoomTo(amount, around) {
    const span = this.duration / (this.duration / CLOSEST) ** amount, [a, b] = this.view;
    const where = around >= a && around <= b ? (around - a) / (b - a) : 0.5;
    this.show(around - span * where, span);
  }

  fit() { this.show(0, this.duration); }

  wheel(e) {
    if (this.simple) return;
    if (e.ctrlKey || e.metaKey || e.altKey) {
      e.preventDefault();
      const t = this.at(e), [a, b] = this.view, span = (b - a) * Math.exp(Math.max(-60, Math.min(60, e.deltaY)) * 0.006);
      this.show(t - ((t - a) / (b - a)) * span, span);
    } else if (this.view[1] - this.view[0] < this.duration - 0.5) {
      e.preventDefault();
      const span = this.view[1] - this.view[0];
      this.show(this.view[0] + ((e.deltaX || e.deltaY) / this.width) * span, span);
    }
  }

  pan(e) {
    const box = this.map.getBoundingClientRect(), span = this.view[1] - this.view[0];
    const to = (ev) => this.show(((ev.clientX - box.left) / box.width) * this.duration - span / 2, span);
    to(e);
    this.follow(e, this.map, to);
  }

  // --- pointer ---

  follow(e, node, move, done = () => {}) {
    node.setPointerCapture(e.pointerId);
    const end = (ev) => {
      node.removeEventListener("pointermove", move);
      node.removeEventListener("pointerup", end);
      node.removeEventListener("pointercancel", end);
      done(ev);
    };
    node.addEventListener("pointermove", move);
    node.addEventListener("pointerup", end);
    node.addEventListener("pointercancel", end);
  }

  breakAt(e) { return this.breaks.find((b) => b.uid === Number(e.target.closest?.("[data-uid]")?.dataset.uid)); }

  press(e) {
    if (e.button !== 0 || e.ctrlKey) return; // on a Mac, Ctrl and a click open the menu
    const grip = e.target.closest("[data-side]"), b = this.breakAt(e);
    this.hover.hidden = true;
    if (grip && b && !this.simple && !this.locked) {
      e.preventDefault();
      const side = grip.dataset.side;
      this.emit("select", b.uid);
      this.emit("grab", { uid: b.uid, side });
      let moved = false;
      const offset = this.at(e) - b[side], points = this.points(side, b);
      return this.follow(e, this.lanes, (ev) => {
        if (!moved && Math.abs(ev.clientX - e.clientX) < 2) return;
        moved = true;
        this.emit("edge", { uid: b.uid, side, t: this.snapped(this.at(ev) - offset, points, ev) });
      }, () => { this.release(); this.emit("drop", { uid: b.uid, side, moved }); });
    }
    if (b && !this.simple) return this.emit("select", b.uid);
    const draws = e.target === this.blocks && !this.simple && !this.locked;
    const points = this.points(draws ? "both" : null), to = (ev) => this.snapped(this.at(ev), points, ev);
    if (draws) return this.sketch(e, to);
    const go = (ev) => this.emit("seek", { t: to(ev), done: false });
    go(e);
    return this.follow(e, this.lanes, go, (ev) => { const t = to(ev); this.release(); this.emit("seek", { t, done: true }); });
  }

  /** Dragging over an empty part of the breaks draws a new one. A click only moves the playhead. */
  sketch(e, to) {
    const from = to(e);
    let moved = false;
    this.follow(e, this.lanes, (ev) => {
      if (!moved && Math.abs(ev.clientX - e.clientX) < 4) return;
      this.emit("sketch", { from, to: to(ev), first: !moved });
      moved = true;
    }, () => {
      this.release();
      if (moved) this.emit("sketched"); else this.emit("seek", { t: from, done: true });
    });
  }

  context(e) {
    if (this.simple) return;
    e.preventDefault();
    this.hover.hidden = true;
    const t = e.clientX || e.clientY ? this.snapped(this.at(e), this.points(null), e) : this.time; // opened with the keyboard
    this.release();
    this.emit("menu", { t, uid: this.breakAt(e)?.uid, x: e.clientX, y: e.clientY });
  }

  /** What can be snapped to: as the start, the end or either of a break, or as the playhead. */
  points(side, moving) {
    if (!this.snap || this.simple) return [];
    const edges = this.breaks.filter((b) => b !== moving).flatMap((b) => [b.start, b.end]);
    const cuts = side || this.scale > CLOSE ? this.record.junctions || [] : []; // the playhead must stay free to move
    const own = moving && Math.abs(this.time - moving[side]) < 0.05; // the playhead may still be where this edge was
    return [...edges, ...cuts.flatMap(([a, b]) => (side === "start" ? [a] : side === "end" ? [b] : [a, b])), ...(side && !own ? [this.time] : [])];
  }

  snapped(t, points, { altKey }) {
    const near = altKey ? Infinity : points.reduce((best, p) => (Math.abs(p - t) < Math.abs(best - t) ? p : best), Infinity);
    const caught = Math.abs(near - t) * this.scale <= SNAP;
    this.cursor.classList.toggle("caught", caught);
    return caught ? near : t;
  }

  release() { this.cursor.classList.remove("caught"); }

  point(e) {
    if (this.simple || e.pointerType === "touch" || e.buttons) { this.hover.hidden = true; return; }
    const t = this.at(e), box = this.node.getBoundingClientRect(), [picture, text] = this.hover.children;
    picture.hidden = !this.paint(picture, t);
    text.textContent = clock(t);
    this.hover.hidden = false;
    const half = this.hover.offsetWidth / 2, x = Math.max(half + 6, Math.min(e.clientX - box.left, box.width - half - 6));
    this.hover.style.left = `${x}px`;
    this.hover.style.top = `${this.lanes.getBoundingClientRect().top - box.top - 4}px`;
  }

  // --- pictures ---

  /** Draw the nearest picture of the filmstrip. Returns false while there is none. */
  paint(canvas, t) {
    if (!this.filmPicture) return false;
    const { step, count, columns, width, height } = this.film, n = Math.min(count - 1, Math.max(0, Math.floor(t / step)));
    canvas.getContext("2d").drawImage(this.filmPicture, (n % columns) * width, Math.floor(n / columns) * height, width, height, 0, 0, canvas.width, canvas.height);
    return true;
  }

  picture(t) {
    const key = t.toFixed(1), known = this.pictures.get(key);
    if (known) return known.complete && known.naturalWidth ? known : null;
    if (!this.queue.includes(key)) this.queue.push(key);
    return null;
  }

  fetchPictures(wanted) {
    this.queue = this.queue.filter((k) => wanted.has(k));
    while (this.busy < 2 && this.queue.length) {
      const key = this.queue.shift(), image = new Image(), record = this.record;
      const done = () => { this.busy--; if (this.record === record) this.later(); };
      this.busy++;
      image.onload = image.onerror = done;
      image.src = `api/recordings/${record.id}/frame?size=tile&t=${key}`;
      this.pictures.set(key, image);
    }
  }

  later() {
    if (!this.pending) this.pending = requestAnimationFrame(() => { this.pending = 0; if (this.record) this.draw(); });
  }

  // --- drawing ---

  draw() {
    if (!this.record || !this.view || !this.breaks || !this.lanes.clientWidth) return;
    this.colors = Object.fromEntries(["ink", "soft", "line", "wave", "up", "ad"].map((n) => [n, getComputedStyle(this.node).getPropertyValue(`--${n}`).trim()]));
    this.drawRuler();
    this.drawBlocks();
    if (!this.simple) {
      this.drawVideo();
      this.drawAudio();
      this.drawSignal();
    }
    this.placeCursor();
  }

  surface(canvas) {
    const ratio = devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight;
    if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(h * ratio)) {
      canvas.width = Math.round(w * ratio);
      canvas.height = Math.round(h * ratio);
    }
    const g = canvas.getContext("2d");
    g.setTransform(ratio, 0, 0, ratio, 0, 0);
    g.clearRect(0, 0, w, h);
    return [g, w, h];
  }

  drawRuler() {
    const [g, w, h] = this.surface(this.ruler), step = TICKS.find((s) => s * this.scale > 74) ?? 3600;
    g.font = `11px ${getComputedStyle(this.node).fontFamily}`;
    g.textBaseline = "middle";
    for (let n = Math.ceil(this.view[0] / step); n * step <= this.view[1]; n++) {
      const x = Math.round(this.x(n * step)) + 0.5;
      g.fillStyle = this.colors.line;
      g.fillRect(x, 4, 1, h - 4);
      for (let k = 1; k < 5; k++) g.fillRect(x + (k * step * this.scale) / 5, h - 5, 1, 5);
      if (x < w - 50) { g.fillStyle = this.colors.soft; g.fillText(clock(n * step), x + 5, h / 2); }
    }
  }

  drawBlocks() {
    this.blocks.classList.toggle("free", !this.locked && !this.simple);
    const marks = (list) => list.map((b) => {
      const left = Math.max(-4, this.x(b.start)), right = Math.min(this.width + 4, this.x(b.end));
      return right < 0 || left > this.width ? null : { b, left, width: Math.max(2, right - left) };
    }).filter(Boolean);
    const seen = marks(this.breaks);
    const kind = (b) => `${b.kind === "commercial" ? "" : "other "}${b.on ? "" : "off "}${b.open ? "open " : ""}${b.uid === this.selected ? "on" : ""}`;
    this.blocks.replaceChildren(...seen.map(({ b, left, width }) => el("div", { class: `block ${kind(b)}`, style: `left:${left}px;width:${width}px`, data: { uid: b.uid }, title: `${b.label} ${clock(b.start)}–${clock(b.end)}` },
      width > 36 && el("span", {}, length(b.end - b.start)), el("i", { data: { side: "start" } }), el("i", { data: { side: "end" } }))));
    this.tints.replaceChildren(...seen.map(({ b, left, width }) => el("div", { class: `tint ${kind(b)}`, style: `left:${left}px;width:${width}px`, data: b.uid === this.selected ? { uid: b.uid } : {} },
      b.uid === this.selected && [el("i", { data: { side: "start" } }), el("i", { data: { side: "end" } })])),
    ...(this.record.gaps || []).map(([a, b]) => el("div", { class: "gap", title: "No signal", style: `left:${this.x(a)}px;width:${Math.max(2, (b - a) * this.scale)}px` })));
    const [list, view] = this.map.children, part = (t) => `${(t / this.duration) * 100}%`;
    list.replaceChildren(...this.breaks.filter((b) => b.on).map((b) => el("i", { class: b.kind === "commercial" ? "" : "other", style: `left:${part(b.start)};width:${part(b.end - b.start)}` })));
    view.style.cssText = `left:${part(this.view[0])};width:${part(this.view[1] - this.view[0])}`;
  }

  drawVideo() {
    const [g, w, h] = this.surface(this.video), start = this.view[0] * this.scale, seconds = TILE / this.scale, wanted = new Set();
    const step = STEPS.findLast((s) => s <= Math.max(seconds, 0.4));
    const fine = !this.film || seconds < this.film.step * 0.7;
    for (let k = Math.floor(start / TILE); k * TILE < start + w; k++) {
      const middle = (k + 0.5) * seconds, x = k * TILE - start;
      if (middle > this.duration + seconds / 2) break;
      let drawn = false;
      if (fine) {
        const t = Math.max(0, Math.min(this.duration - 1, (Math.floor(middle / step) + 0.5) * step)), image = this.picture(t);
        wanted.add(t.toFixed(1));
        if (image) {
          const high = Math.min(h, (TILE / image.naturalWidth) * image.naturalHeight);
          g.drawImage(image, x, (h - high) / 2, TILE, high);
          drawn = true;
        }
      }
      if (!drawn && this.filmPicture) {
        const { step: every, count, columns, width, height } = this.film, n = Math.max(0, Math.min(count - 1, Math.floor(middle / every)));
        g.drawImage(this.filmPicture, (n % columns) * width, Math.floor(n / columns) * height, width, height, x, 0, TILE, h);
      }
    }
    this.fetchPictures(wanted);
  }

  drawAudio() {
    const [g, w, h] = this.surface(this.audio);
    if (!this.sound) return;
    g.fillStyle = this.colors.wave;
    for (let x = 0; x < w; x++) {
      const a = Math.floor((this.view[0] + x / this.scale) * 20), b = Math.max(a + 1, Math.floor((this.view[0] + (x + 1) / this.scale) * 20));
      let top = 0;
      if (b - a > 12) { // many values per pixel: their average shows more than their maximum
        for (let i = a; i < b; i++) top += this.sound[i] || 0;
        top /= b - a;
      } else for (let i = a; i < b; i++) top = Math.max(top, this.sound[i] || 0);
      const high = Math.max(1, (top / 255) ** 1.6 * (h - 6));
      g.fillRect(x, (h - high) / 2, 1, high);
    }
  }

  drawSignal() {
    const [g, w, h] = this.surface(this.signal), { curve, step } = this.record;
    if (!curve?.length) return;
    const middle = h / 2, y = (v) => middle - Math.max(-1, Math.min(1, v / 0.4)) * (middle - 3);
    const first = Math.max(0, Math.floor(this.view[0] / step) - 1), last = Math.min(curve.length - 1, Math.ceil(this.view[1] / step) + 1);
    for (const [color, above] of [[this.colors.up, true], [this.colors.ad, false]]) {
      g.beginPath();
      g.moveTo(this.x((first + 0.5) * step), middle);
      for (let i = first; i <= last; i++) g.lineTo(this.x((i + 0.5) * step), above ? Math.min(middle, y(curve[i])) : Math.max(middle, y(curve[i])));
      g.lineTo(this.x((last + 0.5) * step), middle);
      g.fillStyle = color;
      g.fill();
    }
    if (this.scale > CLOSE) {
      g.fillStyle = this.colors.ink;
      for (const [a, b, strength] of this.record.junctions || []) {
        const x = this.x((a + b) / 2);
        if (x >= 0 && x <= w) { g.globalAlpha = 0.25 + 0.6 * Math.max(0, strength); g.fillRect(Math.round(x), h - 7, 1, 7); }
      }
      g.globalAlpha = 1;
    }
  }

  placeCursor() {
    if (!this.view) return;
    const x = this.x(this.time);
    this.cursor.style.transform = `translateX(${x}px)`;
    this.cursor.hidden = x < -1 || x > this.width + 1;
    this.cursor.setAttribute("aria-valuemin", "0");
    this.cursor.setAttribute("aria-valuemax", String(Math.round(this.duration)));
    this.cursor.setAttribute("aria-valuenow", String(Math.round(this.time)));
    this.cursor.setAttribute("aria-valuetext", clock(this.time));
  }
}
