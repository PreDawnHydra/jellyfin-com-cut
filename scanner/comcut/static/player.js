// Plays recordings. The scanner converts them on request, and only what is about to be watched.

const TYPE = 'video/mp4; codecs="avc1.42c01f, mp4a.40.2"';
const Source = window.ManagedMediaSource || window.MediaSource; // iPhones only have the first
const AHEAD = 30, AHEAD_PAUSED = 4, BEHIND = 60;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export class Player extends EventTarget {
  static supported = Boolean(Source?.isTypeSupported?.(TYPE));

  constructor(video) {
    super();
    this.video = video;
    this.skips = [];
    this.skipping = true;
    this.turn = 0;
    this.origin = 0; // where playback was last put by hand: a break is only skipped when played into
    video.disableRemotePlayback = true;
    video.addEventListener("seeked", () => { if (this.covered(video.currentTime)) this.emit("picture"); });
    for (const name of ["play", "pause"]) video.addEventListener(name, () => this.emit("state"));
    this.loop = () => { this.tick(); this.frame = requestAnimationFrame(this.loop); };
  }

  emit(name, detail) { this.dispatchEvent(new CustomEvent(name, { detail })); }

  open(id, duration) {
    this.close();
    this.id = id;
    this.duration = duration;
    this.origin = this.want = 0;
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

  /** Seconds that will play from `t` on without loading more, breaks left out. */
  ahead(t) {
    let sum = 0;
    for (const [a, b] of this.ranges()) {
      if (b <= t) continue;
      if (a > t + 0.1) { // a hole, which is fine where a break is
        const skip = this.skipping && this.skips.find(([s, e]) => s > this.origin && Math.abs(s - t) < 0.5 && Math.abs(e - a) < 0.5);
        if (!skip) break;
        t = a;
      }
      sum += b - t;
      t = b;
    }
    return sum;
  }

  // --- control ---

  setSkips(skips) {
    const text = JSON.stringify(skips);
    if (text === JSON.stringify(this.skips)) return;
    this.skips = skips;
    if (this.loading) this.load(this.time);
  }

  setSkipping(on) {
    this.skipping = on;
    this.origin = this.time;
    if (this.loading) this.load(this.time);
  }

  seek(t) {
    t = Math.max(0, Math.min(t, this.duration - 0.1));
    this.origin = t;
    this.move(t);
  }

  move(t) {
    this.want = t;
    this.failed = false;
    if (!this.source) return;
    if (this.source.readyState === "open") this.video.currentTime = t;
    else this.ready.then(() => { this.video.currentTime = this.want; });
    if (!this.covered(t) || !this.loading) this.load(t);
  }

  async play() {
    if (this.time >= this.duration - 0.3) this.seek(0);
    if (!this.loading) this.load(this.time);
    try { await this.video.play(); } catch { /* paused again before it started */ }
  }

  pause() { this.video.pause(); }

  tick() {
    if (!this.source || this.source.readyState === "closed") return;
    const t = this.time;
    if (!this.video.paused && !this.video.seeking) {
      const skip = this.skipping && this.skips.find(([a, b]) => a > this.origin + 0.05 && t >= a - 0.08 && t < b);
      if (skip) {
        if (skip[1] >= this.duration - 0.5) this.pause();
        else { this.origin = skip[1]; this.move(skip[1]); }
      } else if (t >= this.duration - 0.2) this.pause();
      else if (!this.covered(t) && !this.loading) this.load(t);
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
    while (current() && at < this.duration - 0.1) {
      const loaded = this.loadedTo(at);
      if (loaded - at > 0.2) { at = loaded; continue; }
      const skips = this.skipping ? this.skips.filter(([a]) => a > from + 0.05) : [];
      const inside = skips.find(([a, b]) => at >= a - 0.25 && at < b - 0.05);
      if (inside) { at = inside[1]; continue; }
      if (this.ahead(this.time) > (this.video.paused ? AHEAD_PAUSED : AHEAD)) { await sleep(300); continue; }
      const to = Math.min(...skips.map(([a]) => a).filter((a) => a > at), this.duration);
      const whole = await this.fetch(current, at, to);
      if (!current()) return;
      const end = this.loadedTo(at + 0.05);
      if (whole && end >= to - 1) at = to;
      else if (end > at + 0.3) at = end;
      else if (++misses > 2) throw new Error("Playback failed");
      else await sleep(600);
    }
  }

  /** Load one stretch. Returns whether it arrived completely. */
  async fetch(current, at, to) {
    const request = this.request = new AbortController();
    try {
      const reply = await fetch(`api/recordings/${this.id}/video?t=${at.toFixed(3)}&to=${to.toFixed(3)}`, { signal: request.signal });
      if (!reply.ok) return false;
      await this.change((b) => { b.abort(); b.timestampOffset = at; });
      const reader = reply.body.getReader();
      for (;;) {
        const { done, value } = await reader.read();
        if (!current()) return false;
        if (done) return true;
        await this.append(value);
        while (current() && this.ahead(this.time) > (this.video.paused ? AHEAD_PAUSED : AHEAD)) await sleep(300);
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
