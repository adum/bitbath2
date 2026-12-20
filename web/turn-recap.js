// A visual annotation of the live board. Playback has its own clock and
// never seeks the viewer, submits orders or waits for an animation to finish.
/* global BitbathPieces, BitbathTurnReport */
"use strict";

const BitbathRecap = (() => {
  const V = window.bitbathViewer, v = V.state, $ = V.$, el = V.el;
  const layer = $("recap-layer"), dialog = $("last-dialog"), replay = $("replay-last");
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const clamp = n => Math.max(0, Math.min(1, n));

  class Recap {
    constructor(game) {
      this.game = game;
      this.events = [];
      this.tally = [];
      this.mode = "";
      this.rendered = false;
      this.wake = () => this.tick(performance.now());
    }

    set(report) {
      this.stop();
      const { events, tally } = report ? BitbathTurnReport.summarize(this.game.world, this.game.human, report)
        : { events: [], tally: [] };
      this.events = events;
      this.tally = tally;
      this.rendered = false;
    }

    render() {
      if (this.rendered) return;
      this.rendered = true;
      const tally = $("play-tally"), log = $("play-log"), last = $("play-last");
      tally.replaceChildren();
      log.replaceChildren();
      const totals = [];
      for (const [label, count, bad] of this.tally) {
        if (!count) continue;
        const cell = el("span", "", bad ? "bad" : "good");
        cell.append(el("b", String(count)), " " + label);
        tally.append(cell);
        totals.push(cell.textContent);
      }
      for (const event of this.events) {
        const row = el("button", "", event.kind);
        row.type = "button";
        row.append(el("b", V.capitalize(event.title)), el("strong", event.result), el("small", event.detail));
        row.onpointerenter = e => { if (e.pointerType === "mouse") this.start("preview", event); };
        row.onfocus = () => this.start("preview", event);
        row.onpointerleave = row.onblur = () => {
          if (this.mode === "preview" && this.items[0] === event) this.stop();
        };
        row.onclick = () => {
          dialog.close();
          this.start("single", event);
        };
        log.append(row);
      }
      const count = this.events.length;
      const first = this.game.human === 1 && v.state.round === 1;
      const quiet = this.tally.length ? "No visible changes" : first ? "Yet to move" : "No report yet";
      const summary = totals.join(" · ") || (count ? count + (count === 1 ? " event" : " events") : quiet);
      $("quiet-turn").textContent = count ? "" : quiet;
      $("last-heading").textContent = this.game.botName + "’s last turn";
      $("last-player").textContent = this.game.botName;
      $("last-result").textContent = totals[0] || summary;
      last.title = summary;
      last.classList.toggle("has-events", !!count);
      replay.hidden = $("replay-report").hidden = !count;
      this.button(false);
    }

    button(playing) {
      replay.classList.toggle("playing", playing);
      replay.querySelector("span").textContent = playing ? "Stop" : "Replay";
      replay.title = playing ? "Stop replay" : "Replay " + this.game.botName + "’s last turn";
      replay.setAttribute("aria-label", replay.title);
    }

    stop() {
      if (!this.mode) return;
      cancelAnimationFrame(this.frame);
      document.removeEventListener("visibilitychange", this.wake);
      if (this.mode === "replay") this.button(false);
      this.mode = "";
      layer.hidden = true;
    }

    start(mode, event) {
      this.stop();
      if (!this.events.length || this.game.closed || this.game.over || v.play !== this.game) return;
      if (mode === "quick" && dialog.open) return;
      this.mode = mode;
      this.items = event ? [event] : mode === "quick" ? BitbathTurnReport.highlights(this.events) : this.events;
      this.index = -1;
      this.started = null;
      if (mode === "replay") this.button(true);
      if (mode !== "quick") $("turn-banner").classList.remove("show");
      this.tick(performance.now());
    }

    // Only explicit review may pan to an off-screen hex. Never change the
    // selection, camera or zoom when the turn comes back automatically.
    reveal(at) {
      const [x, y] = V.center(...at);
      const { w, h, size } = v.geo;
      const pad = size * .8;
      if (x >= pad && x <= w - pad && y >= pad && y <= h - pad) return;
      v.pan[0] += w / 2 - x;
      v.pan[1] += h / 2 - y;
      V.redrawAll();
    }

    tick(now) {
      if (!this.mode || this.game.closed || this.game.over || v.play !== this.game) return this.stop();
      // A turn can come back in a background tab. Start its clock when seen.
      if (document.hidden && this.mode === "quick") {
        this.started = null;
        document.addEventListener("visibilitychange", this.wake, {once:true});
        return;
      }
      if (this.started === null) this.started = now;
      const quick = this.mode === "quick", preview = this.mode === "preview";
      const n = this.items.length;
      const life = quick ? 1120 : this.mode === "single" ? 1800 : 1300;
      const gap = quick ? Math.min(365, 1450 / Math.max(1, n - 1)) : life;
      // The next animation frame can be timestamped just before start().
      const elapsed = preview ? life / 2 : Math.max(0, now - this.started);
      if (elapsed >= life + (n - 1) * gap) return this.stop();
      const index = Math.min(n - 1, Math.floor(elapsed / gap));
      if (index !== this.index) {
        this.index = index;
        if (!quick && !preview) this.reveal(this.items[index].at);
      }
      const { w, h, dpr } = v.geo;
      if (layer.width !== Math.round(w * dpr)) layer.width = Math.round(w * dpr);
      if (layer.height !== Math.round(h * dpr)) layer.height = Math.round(h * dpr);
      layer.hidden = false;
      const ctx = layer.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      const occupied = [];
      for (let i = index; i >= 0; --i) {
        const t = (elapsed - gap * i) / life;
        if (t >= 1) break;
        draw(ctx, this.items[i], t, quick, preview || motion.matches, occupied);
      }
      if (!preview) this.frame = requestAnimationFrame(t => this.tick(t));
    }
  }

  function draw(ctx, e, time, quick, still, occupied) {
    const { size: s, w, h } = v.geo, [x, y] = V.center(...e.at);
    const t = still ? .55 : time;
    const hit = e.kind === "hit", capture = e.kind === "capture";
    const team = V.playerColor(3 - v.play.human);
    const ink = e.kind === "gone" ? V.cssVar("--muted") : capture || e.kind === "sight" ? team
      : v.dark ? "#ff9b93" : "#ad302c";
    ctx.save();
    ctx.lineCap = ctx.lineJoin = "round";
    ctx.globalAlpha = clamp((1 - t) / .22);
    const base = ctx.globalAlpha;
    const title = V.capitalize(e.title) + " · " + e.result;
    // Point to an offscreen event without pulling the player away from the
    // part of the board they are looking at.
    const edge = x < 0 ? "←" : x > w ? "→" : y < 0 ? "↑" : y > h ? "↓" : "";
    if (edge) {
      const cy = Math.max(18, Math.min(h - 18, y));
      label(ctx, edge + " " + title, ink, x, [cy], occupied);
      ctx.restore();
      return;
    }
    if (hit) {
      const [ax, ay] = V.center(...e.from);
      const dist = Math.hypot(x - ax, y - ay);
      if (dist > s) {
        const start = .42 * s / dist, end = start + (1 - start - .52 * s / dist) * clamp(t / .2);
        const point = f => [ax + (x - ax) * f, ay + (y - ay) * f];
        const pts = [point(start), point(end)], tip = Math.max(6, s * .35);
        ctx.strokeStyle = ctx.fillStyle = V.cssVar("--panel");
        ctx.lineWidth = Math.max(2.5, s * .11) + 3;
        V.arrow(ctx, pts, tip);
        ctx.lineWidth = 3;
        ctx.stroke();
        ctx.strokeStyle = ctx.fillStyle = team;
        ctx.lineWidth = Math.max(2.5, s * .11);
        V.arrow(ctx, pts, tip);
        if (e.retaliation && t > .2) cross(ctx, ax, ay, s);
      }
    }
    const impact = clamp((t - (hit ? .16 : 0)) * 3);
    ctx.lineWidth = Math.max(2, s * .08);
    ctx.strokeStyle = ink;
    if (e.previous && !quick) {
      // Show the last observed hex without implying a path between sightings.
      ctx.globalAlpha = base * .55;
      ctx.setLineDash([4, 4]);
      V.hexPath(ctx, ...V.center(...e.previous), s * .85);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    ctx.globalAlpha = base * .9;
    if (e.kind === "gone") ctx.setLineDash([4, 4]);
    V.hexPath(ctx, x, y, s * (capture ? .94 : .85));
    ctx.stroke();
    ctx.setLineDash([]);
    if (!still && impact < 1) {
      ctx.globalAlpha = base * (1 - impact);
      V.hexPath(ctx, x, y, s * (.9 + .54 * impact));
      ctx.stroke();
    }
    if (e.lost && e.type) {
      const rad = Math.max(6, s * .45);
      ctx.globalAlpha = base * (.85 - .56 * impact);
      ctx.beginPath();
      ctx.arc(x, y, rad, 0, Math.PI * 2);
      ctx.fillStyle = V.playerColor(v.play.human);
      ctx.fill();
      BitbathPieces.draw(ctx, e.type, v.play.world.unitTypes[e.type]?.name, x, y, rad);
      ctx.globalAlpha = base;
      if (impact > .12) cross(ctx, x, y, s);
    }
    ctx.globalAlpha = base * clamp(impact * 3);
    const text = quick && !e.lost && !capture && e.kind !== "gone" ? e.result : title;
    // Keep the label clear of the incoming arrow and the attacking unit.
    const offset = Math.max(24, s * .84 + 9) + impact * 4;
    const dy = hit && e.from[1] > e.at[1] ? -offset : offset;
    label(ctx, text, ink, x, [y + dy, y - dy], occupied);
    ctx.restore();
  }

  function label(ctx, text, ink, x, positions, occupied) {
    const { size: s, w, h } = v.geo;
    const font = Math.max(12, Math.min(15, s * .45));
    ctx.font = "600 " + font + "px system-ui, sans-serif";
    const width = Math.min(w - 4, Math.ceil(ctx.measureText(text).width) + 16);
    const height = font + 10;
    const cx = Math.max(width / 2 + 2, Math.min(x, w - width / 2 - 2));
    for (const cy of positions) {
      if (cy - height / 2 < 0 || cy + height / 2 > h ||
          occupied.some(box => Math.abs(box.x - cx) < (box.width + width) / 2 + 2 && Math.abs(box.y - cy) < height + 2)) continue;
      occupied.push({x: cx, y: cy, width});
      ctx.beginPath();
      ctx.roundRect(cx - width / 2, cy - height / 2, width, height, 6);
      ctx.fillStyle = V.cssVar("--panel");
      ctx.fill();
      ctx.strokeStyle = ink;
      ctx.lineWidth = 1.4;
      ctx.stroke();
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = ink;
      ctx.fillText(text, cx, cy, Math.max(1, width - 10));
      break;
    }
  }

  function cross(ctx, x, y, s) {
    const r = Math.max(5, .32 * s);
    ctx.beginPath();
    ctx.moveTo(x - r, y - r); ctx.lineTo(x + r, y + r);
    ctx.moveTo(x - r, y + r); ctx.lineTo(x + r, y - r);
    ctx.strokeStyle = V.cssVar("--panel"); ctx.lineWidth = Math.max(5, .21 * s); ctx.stroke();
    ctx.strokeStyle = v.dark ? "#ff9b93" : "#ad302c"; ctx.lineWidth = Math.max(2.5, .11 * s); ctx.stroke();
  }

  replay.onclick = () => {
    const recap = v.play?.recap;
    if (recap?.mode === "replay") recap.stop();
    else recap?.start("replay");
  };
  $("replay-report").onclick = () => {
    dialog.close();
    v.play?.recap.start("replay");
  };
  dialog.addEventListener("close", () => {
    if (v.play?.recap.mode === "preview") v.play.recap.stop();
  });
  // Let the original input through, including the very first click or key.
  function interrupt(e) {
    if (e.target.closest?.("#last-dialog")) return;
    if (e.target.closest?.("#replay-last") && (!e.key || e.key === "Enter" || e.key === " ")) return;
    v.play?.recap.stop();
  }
  document.addEventListener("pointerdown", interrupt, true);
  document.addEventListener("keydown", interrupt, true);
  $("canvas").addEventListener("wheel", interrupt, { passive: true });
  return Recap;
})();
