// Plays recordings. The scanner converts them on request, and only what is about to be watched.

const TYPE = 'video/mp4; codecs="avc1.42c01f, mp4a.40.2"';
const Source = window.ManagedMediaSource || window.MediaSource; // iPhones only have the first
const AHEAD = 30, AHEAD_PAUSED = 4, BEHIND = 60;
// Players hold back what they decoded last, phones up to half a second of sound. To play up to the
// start of a break, they need some of the break as well.
const LEAD = 2;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export class Player extends EventTarget {
  static supported = Boolean(Source?.isTypeSupported?.(TYPE));

  constructor(video) {
    super();
    this.video = video;
    this.skips = [];
    this.holes = []; // stretches without pictures, such as lost signal: [start, end, whether the start is exact]
    this.skipping = true;
    this.turn = 0;
    this.over = false; // played to the end, and not moved since
    this.held = false; // while the playhead is dragged, it stays under the pointer, in breaks as well
    video.disableRemotePlayback = true;
    video.addEventListener("seeked", () => { if (this.covered(video.currentTime)) this.emit("picture"); });
    for (const name of ["play", "pause"]) video.addEventListener(name, () => this.emit("state"));
    this.loop = () => { this.tick(); this.frame = requestAnimationFrame(this.loop); };
    video.addEventListener("timeupdate", () => { if (document.hidden) this.tick(); }); // no animation frames then
  }

  emit(name, detail) { this.dispatchEvent(new CustomEvent(name, { detail })); }

  open(id, duration) {
    this.close();
    this.id = id;
    this.duration = duration;
    this.want = 0;
    this.over = false;
    this.holes = [];
    const source = new Source();
    this.source = source;
    this.url = URL.createObjectURL(source);
    this.ready = new Promise((resolve) => source.addEventListener("sourceopen", () => {
      if (this.source !== source) return;
      this.buffer = source.addSourceBuffer(TYPE);
      source.duration = duration;
      resolve();
    }, { once: true }));
    this.video.src = this.url;
    this.tail = this.ready;
    this.frame = requestAnimationFrame(this.loop);
  }

  close() {
    this.turn++;
    this.request?.abort();
    cancelAnimationFrame(this.frame);
    if (!this.source) return;
    this.video.pause();
    this.video.removeAttribute("src");
    this.video.load();
    URL.revokeObjectURL(this.url);
    this.source = this.buffer = null;
  }

  get time() { return this.video.seeking || this.video.readyState < 2 ? this.want : this.video.currentTime; }
  get paused() { return this.video.paused; }
  get waiting() { return Boolean(this.source) && (this.video.seeking || this.video.readyState < 3) && !this.failed; }

  // --- what is loaded ---

  ranges() {
    const list = this.buffer && this.source?.readyState !== "closed" ? this.buffer.buffered : [];
    return Array.from({ length: list.length }, (_, i) => [list.start(i), list.end(i)]);
  }

  covered(t) { return this.ranges().some(([a, b]) => t >= a - 0.03 && t < b - 0.03); }

  loadedTo(t) { return this.ranges().find(([a, b]) => t >= a - 0.1 && t < b)?.[1] ?? t; }

  /** The breaks that are not played. */
  get breaks() { return this.skipping ? this.skips : []; }

  /** Where playback goes on from `t`: right there, or after the breaks it is in. */
  past(t, early = 0.08) {
    for (;;) {
      const skip = this.breaks.find(([a, b]) => t >= a - early && t < b - 0.05);
      if (!skip) return t;
      t = skip[1];
    }
  }

  /** Seconds that will play from `t` on without loading more. */
  ahead(t) {
    const jumps = [...this.holes, ...this.breaks].sort((x, y) => x[0] - y[0]);
    let sum = 0;
    for (;;) {
      const end = this.loadedTo(t), jump = jumps.find(([from, to]) => to > t + 0.05 && from < end + 0.5);
      if (!jump) return sum + end - t;
      sum += Math.max(0, Math.min(jump[0], end) - t);
      t = jump[1];
    }
  }

  /** Whether playback stands still although it should not, for this many seconds. */
  stuck(t) {
    const now = performance.now();
    if (this.video.paused || this.video.seeking || t !== this.stood?.at || now - this.stood.seen > 1000) this.stood = { at: t, since: now };
    this.stood.seen = now;
    return (now - this.stood.since) / 1000;
  }

  // --- control ---

  setSkips(skips) {
    const text = JSON.stringify(skips);
    if (text === JSON.stringify(this.skips)) return;
    this.skips = skips;
    this.over = false;
    if (this.loading) this.load(this.time);
  }

  setSkipping(on) {
    this.skipping = on;
    this.over = false;
    if (this.loading) this.load(this.time);
  }

  seek(t) {
    this.over = false;
    this.move(Math.max(0, Math.min(t, this.duration - 0.1)), true);
  }

  /** `anew`: loading has to start over from there, because it was on its way somewhere else. */
  move(t, anew = false) {
    this.want = t;
    this.failed = false;
    if (!this.source) return;
    if (this.source.readyState === "open") this.video.currentTime = t;
    else this.ready.then(() => { this.video.currentTime = this.want; });
    if (anew || !this.covered(t) || !this.loading) this.load(t);
  }

  async play() {
    const now = this.time, t = this.past(this.over || now >= this.duration - 0.3 ? 0 : now); // after the end, start over
    if (t >= this.duration - 0.5) return this.emit("nothing");
    this.over = false;
    if (t !== now) this.move(t, true);
    else if (!this.loading) this.load(t);
    try { await this.video.play(); } catch { /* paused again before it started */ }
  }

  pause() { this.video.pause(); }

  end() {
    this.over = true;
    this.pause();
  }

  tick() {
    if (!this.source || this.source.readyState === "closed") return;
    const t = this.time, stuck = this.stuck(t), early = stuck > 0.5 ? 1 : 0.08; // it may run dry just before the spot
    const hole = this.holes.find(([a, b]) => t >= a - early && t < b);
    if (hole && hole[1] > this.duration - 0.5) { // the pictures end before the recording does
      this.end();
      if (!this.covered(t)) this.move(Math.max(0, hole[0] - (hole[2] ? 0.1 : 2)));
    } else if (hole && !this.covered(hole[1] - 0.1)) this.move(hole[1] + 0.01);
    else if (!this.video.paused && !this.held && this.past(t, early) > t) {
      const next = this.past(t, early);
      if (next >= this.duration - 0.5) this.end(); else this.move(next);
    } else if (!this.video.paused && !this.video.seeking) {
      if (t >= this.duration - (stuck > 0.5 ? 1.5 : 0.2)) this.end();
      else if (!this.covered(t) && !this.loading) this.load(t);
      else if (stuck > 4 && this.loadedTo(t) > t + 1) this.video.currentTime = t + 0.1; // loaded and still not playing
    }
    if (this.video.seeking && !this.covered(this.want)) {
      // The first picture can come a moment after the spot that was asked for.
      const near = this.ranges().find(([a]) => a > this.want && a < this.want + 0.5);
      if (near) { this.want = near[0] + 0.01; this.video.currentTime = this.want; }
    }
    this.emit("time");
  }

  // --- loading ---

  /** One change to the buffer at a time. */
  change(work) {
    const done = this.tail.then(() => new Promise((resolve, reject) => {
      if (!this.buffer || this.source.readyState === "closed") return resolve();
      try { work(this.buffer); } catch (e) { return reject(e); }
      if (!this.buffer.updating) return resolve();
      this.buffer.addEventListener("updateend", resolve, { once: true });
    }));
    this.tail = done.catch(() => {});
    return done;
  }

  async append(block) {
    for (let tries = 0; ; tries++) {
      try { return await this.change((b) => b.appendBuffer(block)); } catch (e) {
        if (e.name !== "QuotaExceededError" || tries) throw e;
        await this.change((b) => b.remove(0, Math.max(0.1, this.time - 10)));
      }
    }
  }

  get enough() { return this.ahead(this.time) > (this.video.paused ? AHEAD_PAUSED : AHEAD); }

  load(t) {
    const turn = ++this.turn;
    this.request?.abort();
    this.loading = true;
    this.run(turn, t).catch((e) => {
      if (turn === this.turn) { this.failed = true; this.emit("failed", e.message); }
    }).finally(() => { if (turn === this.turn) this.loading = false; });
  }

  async run(turn, from) {
    const current = () => turn === this.turn;
    let at = from, misses = 0;
    await this.ready;
    if (this.covered(from)) await sleep(150); // dragging asks for a new start many times a second
    while (current() && at < this.duration - 0.1) {
      const loaded = this.loadedTo(at);
      if (loaded - at > 0.2) { at = loaded; continue; }
      // Inside a break, load the picture that was asked for, and then what follows the break.
      const breaks = this.breaks.map(([a, b]) => [from > a && from < b ? from : a, b]);
      const inside = this.holes.find(([a, b]) => at >= a - 0.25 && at < b - 0.05) ?? breaks.find(([a, b]) => at >= a + LEAD - 0.5 && at < b - 0.05);
      if (inside) { at = inside[1]; continue; }
      if (at > from && this.enough) { await sleep(300); continue; }
      const to = Math.min(...breaks.filter(([a, b]) => b > at + 0.05).map(([a, b]) => Math.min(a + LEAD, b)).filter((end) => end > at), this.duration);
      const whole = await this.fetch(current, at, to);
      if (!current()) return;
      if (whole) at = to;
      else if (++misses > 2) throw new Error("Playback failed");
      else await sleep(600);
    }
  }

  /** Load one stretch. Returns whether it arrived completely. */
  async fetch(current, at, to) {
    const request = this.request = new AbortController();
    const known = this.ranges().map(([a]) => a);
    let edge = at;
    const follow = () => { // what arrives is in order, so where it leaves something out there is nothing
      for (;;) {
        const end = this.loadedTo(edge);
        if (end > edge + 0.01) { edge = end; continue; }
        const next = this.ranges().find(([a]) => a > edge && !known.some((k) => Math.abs(k - a) < 0.01));
        if (!next) return;
        if (next[0] > edge + 0.1) this.holes.push([edge, next[0], true]);
        edge = next[1];
      }
    };
    try {
      const reply = await fetch(`api/recordings/${this.id}/video?t=${at.toFixed(3)}&to=${to.toFixed(3)}`, { signal: request.signal });
      if (!reply.ok) return false;
      await this.change((b) => { b.abort(); b.timestampOffset = at; });
      const reader = reply.body.getReader();
      for (;;) {
        const { done, value } = await reader.read();
        if (!current()) return false;
        if (done) {
          if (edge < to - 0.3) this.holes.push([edge, to, edge > at]);
          return true;
        }
        await this.append(value);
        follow();
        while (current() && edge > at + 1 && this.enough) await sleep(300);
        const old = this.time - BEHIND;
        if (this.ranges()[0]?.[0] < old - 30) await this.change((b) => b.remove(0, old));
      }
    } catch (e) {
      if (e.name === "AbortError" || !current()) return false;
      if (e instanceof TypeError) return false; // the connection was lost
      throw e;
    }
  }
}
