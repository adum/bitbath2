// End-of-game effects: a short show over the board when a game is won or
// lost. Each style draws on canvases laid over #board, using the viewer's
// geometry so that waves, cracks and rockets start from real hexes and
// cities. Clicking the board or pressing Escape ends a show early.
//
//   BitbathEndFx.play("win", "conquest", { you: 1, focus: [q, r], sub: "By elimination · round 48" })
//
// `you` is the player the show is for, `focus` the hex where the game was
// decided (the last city taken), and `sub` the line under the title.
(function () {
  "use strict";

  const TAU = Math.PI * 2;
  const GOLD = "#ffcf4d";
  const clamp = (/** @type {number} */ x, a = 0, b = 1) => Math.max(a, Math.min(b, x));
  const easeOut = (/** @type {number} */ x) => 1 - Math.pow(1 - clamp(x), 3);
  const easeIn = (/** @type {number} */ x) => Math.pow(clamp(x), 3);
  const easeInOut = (/** @type {number} */ x) => ((x = clamp(x)) < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);
  const rand = (/** @type {number} */ a, /** @type {number} */ b) => a + Math.random() * (b - a);
  const pick = (/** @type {any[]} */ xs) => xs[Math.floor(Math.random() * xs.length)];
  const dist = (/** @type {{x:number,y:number}} */ a, /** @type {{x:number,y:number}} */ b) => Math.hypot(a.x - b.x, a.y - b.y);

  /** @param {string} color "#rgb", "#rrggbb" or "rgb(…)" @returns {number[]} */
  function rgb(color) {
    const c = color.trim();
    if (c[0] === "#") {
      const n = c.length === 4 ? [...c.slice(1)].map((h) => h + h).join("") : c.slice(1, 7);
      return [0, 2, 4].map((i) => parseInt(n.slice(i, i + 2), 16));
    }
    const m = c.match(/[\d.]+/g);
    return m ? m.slice(0, 3).map(Number) : [128, 128, 128];
  }
  const rgba = (/** @type {string} */ c, /** @type {number} */ a) => "rgba(" + rgb(c).join(",") + "," + clamp(a) + ")";
  /** @param {string} c1 @param {string} c2 @param {number} k */
  function mix(c1, c2, k) {
    const a = rgb(c1), b = rgb(c2);
    return "#" + a.map((x, i) => Math.round(x + (b[i] - x) * k).toString(16).padStart(2, "0")).join("");
  }

  /** A pointy-top hex, as the viewer draws them. */
  function hexPath(/** @type {CanvasRenderingContext2D} */ ctx, /** @type {number} */ x, /** @type {number} */ y, /** @type {number} */ s) {
    ctx.beginPath();
    for (let i = 0; i < 6; i++) {
      const a = (Math.PI / 180) * (60 * i - 30);
      ctx.lineTo(x + s * Math.cos(a), y + s * Math.sin(a));
    }
    ctx.closePath();
  }

  const CSS = `
.fx-root { position: absolute; inset: 0; z-index: 30; overflow: hidden; cursor: pointer; container-type: size;
  transition: opacity .45s ease, background-color .7s ease; user-select: none; -webkit-user-select: none; }
.fx-root.fx-out { opacity: 0; }
.fx-root canvas { position: absolute; inset: 0; width: 100%; height: 100%; }
.fx-card { position: absolute; left: 50%; top: 45%; transform: translate(-50%, -50%); text-align: center; pointer-events: none; white-space: nowrap; }
.fx-word { font: 900 min(15cqw, 150px)/1 "Barlow", "Bahnschrift", "Segoe UI", system-ui, sans-serif; letter-spacing: .06em; text-transform: uppercase; }
.fx-word span { display: inline-block; }
.fx-sub { margin-top: .9em; font: 600 min(2.4cqw, 18px)/1.3 "Segoe UI", system-ui, sans-serif; letter-spacing: .22em; text-transform: uppercase;
  color: #fff; text-shadow: 0 1px 2px rgba(0,0,0,.7), 0 0 18px rgba(0,0,0,.6); opacity: 0; animation: fx-fade .8s ease forwards; animation-delay: var(--sub-delay, 1s); }
@keyframes fx-fade { to { opacity: 1; } }

/* Conquest: gold letters rise one by one, and a sheen runs across them. */
.fx-conquest .fx-word span { color: transparent; -webkit-background-clip: text; background-clip: text; background-repeat: no-repeat;
  background-image: linear-gradient(105deg, transparent 42%, rgba(255,255,255,.95) 50%, transparent 58%),
    linear-gradient(180deg, #fffbe6 0%, #ffe08a 28%, #f0b429 50%, #a8650c 56%, #f7c548 78%, #fff3c4 100%);
  background-size: 320% 100%, 100% 100%; background-position: 160% 0, 0 0;
  filter: drop-shadow(0 2px 0 #6e4204) drop-shadow(0 10px 26px rgba(0,0,0,.55));
  opacity: 0; animation: fx-rise .75s cubic-bezier(.2,1.6,.4,1) forwards, fx-sheen 3.2s ease-in-out infinite;
  animation-delay: calc(var(--i) * 70ms), calc(1.1s + var(--i) * 60ms); }
@keyframes fx-rise { from { opacity: 0; transform: translateY(.55em) scale(.4); } to { opacity: 1; transform: none; } }
@keyframes fx-sheen { 0% { background-position: 160% 0, 0 0; } 40%, 100% { background-position: -60% 0, 0 0; } }

/* Fireworks: the word pops in, glowing in the player's colour. */
.fx-fireworks .fx-word { color: #fff; text-shadow: 0 0 .06em #fff, 0 0 .22em var(--you), 0 0 .55em var(--you), 0 0 1.2em var(--you);
  animation: fx-pop .9s cubic-bezier(.2,1.5,.35,1) .45s both; }
@keyframes fx-pop { 0% { opacity: 0; transform: scale(.15); } 55% { opacity: 1; } 100% { opacity: 1; transform: scale(1); } }

/* Crown: light rays turn behind a ribbon that unfurls, and a crown drops on it. */
.fx-rays { position: absolute; left: 50%; top: 45%; width: 240cqmax; height: 240cqmax; margin: -120cqmax 0 0 -120cqmax; pointer-events: none;
  background: repeating-conic-gradient(from 0deg, rgba(255,210,90,0) 0deg 4deg, rgba(255,214,102,.42) 7deg, rgba(255,210,90,0) 10deg 15deg);
  -webkit-mask-image: radial-gradient(circle, #000 0, rgba(0,0,0,.7) 8%, transparent 26%); mask-image: radial-gradient(circle, #000 0, rgba(0,0,0,.7) 8%, transparent 26%);
  opacity: 0; animation: fx-fade 1.4s ease .25s forwards, fx-spin 50s linear infinite; }
@keyframes fx-spin { to { transform: rotate(360deg); } }
.fx-crown-card .fx-banner { position: relative; display: inline-block; }
.fx-ribbon { position: relative; z-index: 1; padding: .16em .8em .1em;
  background: linear-gradient(180deg, color-mix(in srgb, var(--you) 62%, #fff) 0%, var(--you) 42%, color-mix(in srgb, var(--you) 68%, #000) 100%);
  box-shadow: 0 14px 40px rgba(0,0,0,.45), inset 0 2px 0 rgba(255,255,255,.45), inset 0 -3px 0 rgba(0,0,0,.2);
  clip-path: inset(0 50% 0 50%); animation: fx-unfurl .85s cubic-bezier(.7,0,.2,1) .35s forwards; }
.fx-crown-card .fx-word { font-size: min(10cqw, 104px); color: #fff; letter-spacing: .16em; text-indent: .16em; text-shadow: 0 3px 0 rgba(0,0,0,.28); }
@keyframes fx-unfurl { to { clip-path: inset(0 0 0 0); } }
.fx-tail { position: absolute; top: .42em; width: 1.6em; height: 100%; font-size: min(10cqw, 104px);
  background: color-mix(in srgb, var(--you) 55%, #000); opacity: 0; animation: fx-fade .4s ease 1.05s forwards; }
.fx-tail.l { left: -1.1em; clip-path: polygon(0 0, 100% 0, 100% 100%, 0 100%, .45em 50%); }
.fx-tail.r { right: -1.1em; clip-path: polygon(0 0, 100% 0, calc(100% - .45em) 50%, 100% 100%, 0 100%); }
.fx-crown { display: block; width: min(15cqw, 130px); margin: 0 auto -.2em; position: relative; z-index: 2;
  filter: drop-shadow(0 6px 10px rgba(0,0,0,.45)); opacity: 0; animation: fx-drop .7s cubic-bezier(.3,1.7,.5,1) 1.05s forwards; }
@keyframes fx-drop { from { opacity: 0; transform: translateY(-2.5em) rotate(-12deg) scale(.6); } to { opacity: 1; transform: none; } }

/* Crumble: pale letters gather from far apart, over a red rule. */
.fx-crumble .fx-word { color: #ece6da; opacity: 0; letter-spacing: .7em; text-indent: .7em; text-shadow: 0 6px 30px rgba(0,0,0,.8);
  animation: fx-gather 1.8s cubic-bezier(.2,.8,.2,1) 1.4s forwards; }
@keyframes fx-gather { to { letter-spacing: .16em; text-indent: .16em; opacity: 1; } }
.fx-rule { height: 2px; width: 0; margin: .9em auto 0; background: linear-gradient(90deg, transparent, #d0463b, transparent);
  animation: fx-grow 1.3s ease 2.1s forwards; }
@keyframes fx-grow { to { width: min(60cqw, 520px); } }

/* Overrun: the word lands like a stamp. */
.fx-overrun .fx-word { color: #f4efe8; text-shadow: 0 4px 0 rgba(0,0,0,.35), 0 0 40px rgba(0,0,0,.75);
  animation: fx-stamp .45s cubic-bezier(.55,0,.75,0) 1.05s both; }
@keyframes fx-stamp { from { opacity: 0; transform: scale(2.6); filter: blur(12px); } to { opacity: 1; transform: scale(1); filter: blur(0); } }

/* Signal lost: a terminal-style word that keeps glitching. */
.fx-glitch .fx-word { font-family: ui-monospace, "Cascadia Mono", Consolas, monospace; font-weight: 700; color: #ececec; letter-spacing: .08em;
  text-shadow: -.035em 0 rgba(255,40,80,.85), .035em 0 rgba(0,220,255,.85); opacity: 0;
  animation: fx-show 0s linear .05s forwards, fx-jitter 2.6s steps(1) .05s infinite; }
@keyframes fx-show { to { opacity: 1; } }
@keyframes fx-jitter {
  0% { transform: none; clip-path: none; }
  3% { transform: translate(-4px, 1px) skewX(-10deg); text-shadow: -.09em 0 rgba(255,40,80,.9), .09em 0 rgba(0,220,255,.9); }
  6% { transform: none; text-shadow: -.035em 0 rgba(255,40,80,.85), .035em 0 rgba(0,220,255,.85); }
  48% { transform: translate(3px, 0); clip-path: inset(38% 0 34% 0); }
  50% { transform: none; clip-path: none; }
  71% { transform: translate(-2px, -1px); clip-path: inset(0 0 62% 0); }
  73% { transform: none; clip-path: none; }
}
.fx-glitch .fx-sub { font-family: ui-monospace, "Cascadia Mono", Consolas, monospace; text-transform: none; letter-spacing: .04em; color: #9cf0b0;
  text-shadow: 0 0 8px rgba(80,255,140,.5); opacity: 1; animation: none; min-height: 1.3em; }
.fx-caret { display: inline-block; width: .6em; animation: fx-blink 1s steps(1) infinite; }
@keyframes fx-blink { 50% { opacity: 0; } }

/* Plain: for people who ask for less motion. */
.fx-plain .fx-word { color: #fff; text-shadow: 0 2px 0 rgba(0,0,0,.3), 0 0 30px rgba(0,0,0,.6); animation: fx-fade .6s ease both; }
`;

  function addStyles() {
    if (document.getElementById("fx-styles")) return;
    const style = document.createElement("style");
    style.id = "fx-styles";
    style.textContent = CSS;
    document.head.append(style);
  }

  /** @type {any} */ let current = null;

  /**
   * Everything a show needs: the overlay, a canvas on it, a snapshot of the
   * board, and where each hex and city is, in CSS pixels of the board.
   * @param {any} opts
   */
  function setup(opts) {
    const V = /** @type {any} */ (window).bitbathViewer;
    const v = V.state;
    const board = /** @type {HTMLElement} */ (document.getElementById("board"));
    const src = /** @type {HTMLCanvasElement} */ (document.getElementById("canvas"));
    const rect = board.getBoundingClientRect();
    const w = rect.width, h = rect.height, dpr = window.devicePixelRatio || 1;
    const root = document.createElement("div");
    root.className = "fx-root";
    root.setAttribute("aria-hidden", "true");
    const you = V.playerColor(opts.you), foe = V.playerColor(3 - opts.you);
    root.style.setProperty("--you", you);
    root.style.setProperty("--foe", foe);
    board.append(root);

    /** Another canvas on the overlay, scaled so that it draws in CSS pixels. */
    function layer() {
      const c = document.createElement("canvas");
      c.width = Math.round(w * dpr);
      c.height = Math.round(h * dpr);
      root.append(c);
      const x = /** @type {CanvasRenderingContext2D} */ (c.getContext("2d"));
      x.setTransform(dpr, 0, 0, dpr, 0, 0);
      return { c, x };
    }
    const { c: cv, x: ctx } = layer();
    const snap = document.createElement("canvas");
    snap.width = src.width;
    snap.height = src.height;
    /** @type {CanvasRenderingContext2D} */ (snap.getContext("2d")).drawImage(src, 0, 0);

    const size = v.geo.size, W = v.info.width, H = v.info.height;
    const water = new Set(Object.entries(v.info.terrain).filter(([, t]) => /water|sea|ocean|lake/i.test(/** @type {any} */ (t).name)).map(([k]) => k));
    /** @type {{q:number,r:number,x:number,y:number,water:boolean}[]} */
    const hexes = [];
    for (let r = 0; r < H; r++) {
      for (let col = 0; col < W; col++) {
        const q = col - Math.floor(r / 2);
        const [x, y] = V.center(q, r);
        hexes.push({ q, r, x, y, water: water.has(v.info.rows[r][col]) });
      }
    }
    const cities = v.info.cities.map((/** @type {number[]} */ c, /** @type {number} */ i) => {
      const [x, y] = V.center(c[0], c[1]);
      return { x, y, owner: v.state.cities[i][0] };
    });
    const [fx, fy] = opts.focus ? V.center(opts.focus[0], opts.focus[1]) : [w / 2, h / 2];
    const focus = { x: fx, y: fy };
    const maxDist = Math.max(...[[0, 0], [w, 0], [0, h], [w, h]].map(([x, y]) => Math.hypot(x - fx, y - fy)));

    const s = {
      root, cv, ctx, layer, snap, w, h, dpr, size, hexes, cities, focus, maxDist, you, foe,
      mine: cities.filter((/** @type {any} */ c) => c.owner === opts.you),
      sub: opts.sub || "",
      dark: !!v.dark,
      /** @type {{t:number, fn:() => void}[]} */ timers: [],
      /** @type {{t0:number, dur:number, amp:number}[]} */ shakes: [],
      now: 0,
      /** Runs fn once the show is `t` seconds in. @param {number} t @param {() => void} fn */
      at(t, fn) { s.timers.push({ t, fn }); },
      /** Shakes the overlay. @param {number} dur @param {number} amp */
      shake(dur, amp) { s.shakes.push({ t0: s.now, dur, amp }); },
    };
    return s;
  }

  /**
   * The title card: a word, made of one span per letter, and the line under it.
   * @param {any} s @param {string} word @param {string} cls @param {{before?: Element[], wrap?: (w: Element) => Element, after?: Element[], subDelay?: number}} [o]
   */
  function card(s, word, cls, o = {}) {
    const box = document.createElement("div");
    box.className = "fx-card " + cls;
    const wd = document.createElement("div");
    wd.className = "fx-word";
    [...word].forEach((ch, i) => {
      const sp = document.createElement("span");
      sp.textContent = ch;
      sp.style.setProperty("--i", String(i));
      wd.append(sp);
    });
    const sub = document.createElement("div");
    sub.className = "fx-sub";
    sub.textContent = s.sub;
    if (o.subDelay !== undefined) sub.style.setProperty("--sub-delay", o.subDelay + "s");
    box.append(...(o.before || []), o.wrap ? o.wrap(wd) : wd, ...(o.after || []), sub);
    s.root.append(box);
    return { box, word: wd, sub };
  }

  /** A hex of the board cut out of the snapshot, to move on its own. @param {any} s @param {{x:number,y:number}} hx */
  function sprite(s, hx) {
    const R = s.size * 1.03, d = s.dpr, pad = 2, n = Math.ceil((2 * R + 2 * pad) * d);
    const c = document.createElement("canvas");
    c.width = c.height = n;
    const x = /** @type {CanvasRenderingContext2D} */ (c.getContext("2d"));
    x.translate(n / 2, n / 2);
    x.scale(d, d);
    hexPath(x, 0, 0, R);
    x.clip();
    const half = R + pad;
    x.drawImage(s.snap, (hx.x - half) * d, (hx.y - half) * d, 2 * half * d, 2 * half * d, -half, -half, 2 * half, 2 * half);
    return { c, half: n / (2 * d) };
  }

  // Particles, shared by the shows: each has a place, a speed, a life, and
  // how it falls and slows down.

  /**
   * @typedef {{x:number,y:number,vx:number,vy:number,life:number,max:number,size:number,color:string,g:number,drag:number,flicker?:boolean,glow?:boolean}} Particle
   */

  /** @param {CanvasRenderingContext2D} ctx @param {Particle[]} ps @param {number} dt */
  function particles(ctx, ps, dt) {
    for (let i = ps.length - 1; i >= 0; i--) {
      const p = ps[i];
      p.life -= dt;
      if (p.life <= 0) {
        ps.splice(i, 1);
        continue;
      }
      const k = Math.pow(p.drag, dt * 60);
      p.vx *= k;
      p.vy = p.vy * k + p.g * dt;
      p.x += p.vx * dt;
      p.y += p.vy * dt;
      const left = p.life / p.max;
      let a = Math.min(1, left * 1.6);
      if (p.flicker && Math.random() < 0.35) a *= 0.3;
      ctx.globalAlpha = a;
      ctx.fillStyle = p.color;
      const r = p.size * (0.55 + 0.45 * left);
      if (p.glow) {
        ctx.globalAlpha = a * 0.25;
        ctx.beginPath();
        ctx.arc(p.x, p.y, r * 3.2, 0, TAU);
        ctx.fill();
        ctx.globalAlpha = a;
      }
      ctx.beginPath();
      ctx.arc(p.x, p.y, r, 0, TAU);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
  }

  /** A four-pointed twinkle. @param {CanvasRenderingContext2D} ctx */
  function star(ctx, /** @type {number} */ x, /** @type {number} */ y, /** @type {number} */ r, /** @type {string} */ color, /** @type {number} */ a) {
    ctx.globalAlpha = clamp(a);
    ctx.fillStyle = color;
    ctx.beginPath();
    for (let i = 0; i < 8; i++) {
      const rr = i % 2 ? r * 0.22 : r;
      const ang = (i * Math.PI) / 4 - Math.PI / 2;
      ctx.lineTo(x + rr * Math.cos(ang), y + rr * Math.sin(ang));
    }
    ctx.closePath();
    ctx.fill();
    ctx.globalAlpha = 1;
  }

  // The shows. Each sets itself up and returns the function that draws a
  // frame, given the seconds since it began and since the last frame.

  const WIN = {
    /** A wave of the player's colour runs out from the deciding city over every hex; the cities held send up light. */
    conquest(/** @type {any} */ s) {
      const { ctx, w, h, size, focus } = s;
      const speed = s.maxDist / 1.25;
      const tiles = s.hexes.map((/** @type {any} */ hx) => ({ ...hx, t: dist(hx, focus) / speed + rand(0, 0.06) }));
      const beams = s.mine.map((/** @type {any} */ c) => ({ ...c, t: dist(c, focus) / speed, burst: false }));
      /** @type {Particle[]} */ const sparks = [];
      const glints = [];
      s.at(0.85, () => card(s, "Victory", "fx-conquest", { subDelay: 1.3 }));
      return (/** @type {number} */ t, /** @type {number} */ dt) => {
        ctx.clearRect(0, 0, w, h);
        // A shade behind the title, so it reads over any board.
        const dim = easeOut((t - 0.7) / 0.8);
        if (dim > 0) {
          const g = ctx.createRadialGradient(w / 2, h * 0.45, 0, w / 2, h * 0.45, Math.max(w, h) * 0.7);
          g.addColorStop(0, "rgba(8,10,20," + 0.55 * dim + ")");
          g.addColorStop(1, "rgba(8,10,20," + 0.2 * dim + ")");
          ctx.fillStyle = g;
          ctx.fillRect(0, 0, w, h);
        }
        // The wave's front.
        const R = t * speed;
        if (R < s.maxDist * 1.15) {
          const fade = 1 - R / (s.maxDist * 1.15);
          ctx.lineWidth = size * 1.2;
          ctx.strokeStyle = rgba(s.you, 0.35 * fade);
          ctx.beginPath();
          ctx.arc(focus.x, focus.y, Math.max(0, R - size * 0.6), 0, TAU);
          ctx.stroke();
          ctx.lineWidth = 3;
          ctx.strokeStyle = "rgba(255,255,255," + 0.9 * fade + ")";
          ctx.beginPath();
          ctx.arc(focus.x, focus.y, R, 0, TAU);
          ctx.stroke();
        }
        // Each hex lights up as the wave passes it.
        for (const hx of tiles) {
          const k = (t - hx.t) / 0.75;
          if (k < 0 || k > 1) continue;
          const a = 1 - k;
          const sc = 0.5 + 0.48 * easeOut(k * 3);
          hexPath(ctx, hx.x, hx.y, size * sc);
          ctx.fillStyle = rgba(s.you, (hx.water ? 0.32 : 0.6) * a);
          ctx.fill();
          ctx.lineWidth = 2;
          ctx.strokeStyle = "rgba(255,255,255," + 0.85 * a + ")";
          ctx.stroke();
        }
        // Cities held send up a beam, and keep a gold edge that breathes.
        for (const c of beams) {
          const k = t - c.t;
          if (k < 0) continue;
          if (!c.burst) {
            c.burst = true;
            for (let i = 0; i < 18; i++) {
              const ang = rand(0, TAU), sp = rand(60, 220);
              sparks.push({ x: c.x, y: c.y, vx: Math.cos(ang) * sp, vy: Math.sin(ang) * sp - 60, life: rand(0.5, 1), max: 1, size: rand(1.5, 2.8), color: pick([GOLD, "#fff", "#ffe9a8"]), g: 260, drag: 0.94, glow: true });
            }
          }
          const on = easeOut(k / 0.4) * (0.75 + 0.25 * Math.sin(t * 4 + c.x));
          const bh = size * 9;
          const g = ctx.createLinearGradient(0, c.y - bh, 0, c.y);
          g.addColorStop(0, "rgba(255,214,102,0)");
          g.addColorStop(1, "rgba(255,226,140," + 0.55 * on + ")");
          ctx.fillStyle = g;
          ctx.fillRect(c.x - size * 0.45, c.y - bh, size * 0.9, bh);
          hexPath(ctx, c.x, c.y, size * 0.98);
          ctx.lineWidth = 3;
          ctx.strokeStyle = rgba(GOLD, on);
          ctx.stroke();
        }
        ctx.globalCompositeOperation = "lighter";
        particles(ctx, sparks, dt);
        // Twinkles around the title once it is up.
        if (t > 1.2 && Math.random() < dt * 9) glints.push({ x: w / 2 + rand(-0.36, 0.36) * Math.min(w, 1100), y: h * 0.45 + rand(-0.14, 0.12) * Math.min(w, 1100), t0: t, r: rand(5, 13) });
        for (let i = glints.length - 1; i >= 0; i--) {
          const gl = glints[i], k = (t - gl.t0) / 0.7;
          if (k > 1) glints.splice(i, 1);
          else star(ctx, gl.x, gl.y, gl.r * Math.sin(k * Math.PI), "#fff6d6", Math.sin(k * Math.PI));
        }
        ctx.globalCompositeOperation = "source-over";
      };
    },

    /** Rockets go up from the cities held and burst in the player's colour and gold, while hex confetti falls. */
    fireworks(/** @type {any} */ s) {
      const { ctx, w, h } = s;
      const top = s.layer();
      const scale = clamp(Math.min(w, h) / 800, 0.5, 1.4);
      const palette = [s.you, mix(s.you, "#ffffff", 0.45), GOLD, "#ffffff", "#ffe9a8"];
      const pads = s.mine.length ? s.mine : [{ x: w * 0.3, y: h }, { x: w * 0.7, y: h }];
      requestAnimationFrame(() => (s.root.style.backgroundColor = "rgba(6,8,22,.62)"));
      /** @type {Particle[]} */ const ps = [];
      /** @type {any[]} */ const rockets = [];
      /** @type {any[]} */ const flashes = [];
      const launches = [0.1, 0.22, 0.34];
      for (let t = 0.7; t < 5; t += rand(0.2, 0.42)) launches.push(t);
      let next = 0, pad = 0;
      const confetti = Array.from({ length: 150 }, () => ({
        x: rand(0, w), y: rand(-h * 0.9, -10), vy: rand(50, 110) * scale, sway: rand(10, 40), ph: rand(0, TAU), f: rand(1.5, 3.5),
        rot: rand(0, TAU), vr: rand(-3, 3), r: rand(3.5, 6.5) * scale, color: pick(palette),
      }));
      s.at(0.4, () => card(s, "Victory", "fx-fireworks", { subDelay: 1.2 }));

      function burst(/** @type {any} */ r) {
        const kind = pick(["peony", "peony", "ring", "willow"]);
        const color = pick(palette);
        flashes.push({ x: r.x, y: r.y, t0: s.now, color });
        if (kind === "ring") {
          const tilt = rand(0.45, 0.9), n = 64;
          for (let i = 0; i < n; i++) {
            const a = (i / n) * TAU, sp = 230 * scale;
            ps.push({ x: r.x, y: r.y, vx: Math.cos(a) * sp, vy: Math.sin(a) * sp * tilt, life: rand(1, 1.3), max: 1.3, size: 2.2, color, g: 90, drag: 0.965, glow: true });
          }
        } else if (kind === "willow") {
          for (let i = 0; i < 90; i++) {
            const a = rand(0, TAU), sp = Math.sqrt(Math.random()) * 190 * scale;
            ps.push({ x: r.x, y: r.y, vx: Math.cos(a) * sp, vy: Math.sin(a) * sp, life: rand(1.8, 2.6), max: 2.6, size: 1.7, color: GOLD, g: 55, drag: 0.972, flicker: true, glow: true });
          }
        } else {
          for (let i = 0; i < 110; i++) {
            const a = rand(0, TAU), sp = Math.sqrt(Math.random()) * 270 * scale;
            ps.push({ x: r.x, y: r.y, vx: Math.cos(a) * sp, vy: Math.sin(a) * sp, life: rand(0.9, 1.5), max: 1.5, size: 2.1, color: Math.random() < 0.2 ? "#ffffff" : color, g: 120, drag: 0.968, glow: true });
          }
        }
      }

      return (/** @type {number} */ t, /** @type {number} */ dt) => {
        // Trails: what was drawn fades instead of being cleared.
        ctx.globalCompositeOperation = "destination-out";
        ctx.fillStyle = "rgba(0,0,0," + Math.min(1, dt * 10) + ")";
        ctx.fillRect(0, 0, w, h);
        ctx.globalCompositeOperation = "lighter";
        while (next < launches.length && launches[next] <= t) {
          const p = pads[pad++ % pads.length];
          rockets.push({ x0: p.x, y0: p.y, x: p.x, y: p.y, tx: clamp(p.x + rand(-0.2, 0.2) * w, w * 0.08, w * 0.92), ty: rand(0.1, 0.45) * h, t0: launches[next], dur: rand(0.65, 0.95) });
          next++;
        }
        for (let i = rockets.length - 1; i >= 0; i--) {
          const r = rockets[i], k = (t - r.t0) / r.dur, e = easeOut(k);
          r.x = r.x0 + (r.tx - r.x0) * e;
          r.y = r.y0 + (r.ty - r.y0) * e;
          ps.push({ x: r.x + rand(-1, 1), y: r.y, vx: rand(-15, 15), vy: rand(10, 40), life: rand(0.2, 0.45), max: 0.45, size: 1.4, color: "#ffd98a", g: 40, drag: 0.9 });
          ctx.fillStyle = "#fff";
          ctx.beginPath();
          ctx.arc(r.x, r.y, 2.2, 0, TAU);
          ctx.fill();
          if (k >= 1) {
            rockets.splice(i, 1);
            burst(r);
          }
        }
        for (let i = flashes.length - 1; i >= 0; i--) {
          const f = flashes[i], k = (t - f.t0) / 0.35;
          if (k > 1) {
            flashes.splice(i, 1);
            continue;
          }
          const R = 150 * scale;
          const g = ctx.createRadialGradient(f.x, f.y, 0, f.x, f.y, R);
          g.addColorStop(0, rgba(f.color, 0.45 * (1 - k)));
          g.addColorStop(1, rgba(f.color, 0));
          ctx.fillStyle = g;
          ctx.fillRect(f.x - R, f.y - R, 2 * R, 2 * R);
        }
        particles(ctx, ps, dt);
        ctx.globalCompositeOperation = "source-over";
        // Confetti, crisp, on its own layer.
        const x = top.x;
        x.clearRect(0, 0, w, h);
        if (t > 0.5) {
          for (const c of confetti) {
            c.y += c.vy * dt;
            c.rot += c.vr * dt;
            if (c.y > h + 20) {
              if (t > 5.5) continue;
              c.y = -10;
              c.x = rand(0, w);
            }
            const cx = c.x + Math.sin(t * c.f + c.ph) * c.sway;
            x.save();
            x.translate(cx, c.y);
            x.rotate(c.rot);
            x.scale(1, Math.cos(t * c.f * 1.7 + c.ph));
            hexPath(x, 0, 0, c.r);
            x.fillStyle = c.color;
            x.fill();
            x.restore();
          }
        }
      };
    },

    /** The board dims to a warm glow, light rays turn, a ribbon in the player's colour unfurls and a crown drops on it. */
    crown(/** @type {any} */ s) {
      const { ctx, w, h, size } = s;
      const rays = document.createElement("div");
      rays.className = "fx-rays";
      s.root.append(rays);
      const svg = `<svg class="fx-crown" viewBox="0 0 64 46" aria-hidden="true"><defs><linearGradient id="fx-gold" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff4b8"/><stop offset=".45" stop-color="#f7bf3a"/><stop offset="1" stop-color="#b06d0c"/></linearGradient></defs><path d="M6 15 L19 28 L32 6 L45 28 L58 15 L53 41 H11 Z" fill="url(#fx-gold)" stroke="#7a4806" stroke-width="2" stroke-linejoin="round"/><rect x="11" y="35" width="42" height="6" fill="#d99a20" stroke="#7a4806" stroke-width="2"/><circle cx="6" cy="14" r="3.6" fill="#fff1a6" stroke="#7a4806" stroke-width="1.6"/><circle cx="32" cy="5" r="3.6" fill="#fff1a6" stroke="#7a4806" stroke-width="1.6"/><circle cx="58" cy="14" r="3.6" fill="#fff1a6" stroke="#7a4806" stroke-width="1.6"/><circle cx="32" cy="28" r="3.2" fill="` + s.you + `" stroke="#7a4806" stroke-width="1.4"/></svg>`;
      const holder = document.createElement("div");
      holder.innerHTML = svg;
      s.at(0.05, () =>
        card(s, "Victory", "fx-crown-card", {
          before: [/** @type {Element} */ (holder.firstElementChild)],
          wrap: (wd) => {
            const banner = document.createElement("div");
            banner.className = "fx-banner";
            const l = document.createElement("div"), r = document.createElement("div"), rib = document.createElement("div");
            l.className = "fx-tail l";
            r.className = "fx-tail r";
            rib.className = "fx-ribbon";
            rib.append(wd);
            banner.append(l, r, rib);
            return banner;
          },
          subDelay: 1.5,
        }),
      );
      /** @type {any[]} */ const motes = [];
      return (/** @type {number} */ t, /** @type {number} */ dt) => {
        ctx.clearRect(0, 0, w, h);
        const k = easeOut(t / 0.9);
        ctx.fillStyle = "rgba(14,10,4," + 0.55 * k + ")";
        ctx.fillRect(0, 0, w, h);
        const g = ctx.createRadialGradient(w / 2, h * 0.45, 0, w / 2, h * 0.45, Math.max(w, h) * 0.6);
        g.addColorStop(0, "rgba(255,200,90," + 0.28 * k + ")");
        g.addColorStop(1, "rgba(255,200,90,0)");
        ctx.fillStyle = g;
        ctx.fillRect(0, 0, w, h);
        // The cities held glow gold through the shade.
        for (const c of s.mine) {
          const on = k * (0.7 + 0.3 * Math.sin(t * 3 + c.x));
          hexPath(ctx, c.x, c.y, size * 0.98);
          ctx.fillStyle = rgba(GOLD, 0.22 * on);
          ctx.fill();
          ctx.lineWidth = 2.5;
          ctx.strokeStyle = rgba(GOLD, on);
          ctx.stroke();
        }
        // Motes of light drift up.
        if (Math.random() < dt * 40) motes.push({ x: rand(0, w), y: h + 10, vy: rand(25, 70), r: rand(1, 2.8), ph: rand(0, TAU), life: rand(4, 8) });
        ctx.globalCompositeOperation = "lighter";
        for (let i = motes.length - 1; i >= 0; i--) {
          const m = motes[i];
          m.y -= m.vy * dt;
          m.life -= dt;
          if (m.y < -10 || m.life <= 0) {
            motes.splice(i, 1);
            continue;
          }
          const x = m.x + Math.sin(t * 0.8 + m.ph) * 14;
          ctx.globalAlpha = 0.25 * k;
          ctx.fillStyle = GOLD;
          ctx.beginPath();
          ctx.arc(x, m.y, m.r * 3, 0, TAU);
          ctx.fill();
          ctx.globalAlpha = 0.9 * k;
          ctx.fillStyle = "#fff3c4";
          ctx.beginPath();
          ctx.arc(x, m.y, m.r, 0, TAU);
          ctx.fill();
        }
        ctx.globalAlpha = 1;
        ctx.globalCompositeOperation = "source-over";
      };
    },
  };

  const LOSE = {
    /** Cracks run out from the city lost, then the board breaks up hex by hex and falls away into the dark. */
    crumble(/** @type {any} */ s) {
      const { ctx, w, h, size, focus } = s;
      const speed = s.maxDist / 1.6;
      const tiles = s.hexes.map((/** @type {any} */ hx) => ({
        ...hx, img: sprite(s, hx), t: 0.5 + dist(hx, focus) / speed + rand(0, 0.25),
        vx: rand(-50, 50), vy: rand(-90, 10), spin: rand(-2.6, 2.6), dusted: false,
      }));
      // Cracks: wandering lines out from the city lost, some of them forking.
      /** @type {{pts:number[][], len:number, t0:number}[]} */ const cracks = [];
      function crack(/** @type {number} */ x, /** @type {number} */ y, /** @type {number} */ ang, /** @type {number} */ len, /** @type {number} */ t0, depth = 0) {
        const pts = [[x, y]];
        let l = 0;
        while (l < len) {
          const step = rand(8, 22);
          ang += rand(-0.5, 0.5);
          x += Math.cos(ang) * step;
          y += Math.sin(ang) * step;
          l += step;
          pts.push([x, y]);
          if (depth < 2 && Math.random() < 0.12) crack(x, y, ang + pick([-1, 1]) * rand(0.5, 1.1), len * rand(0.25, 0.5), t0 + l / 900, depth + 1);
        }
        cracks.push({ pts, len, t0 });
      }
      const n = 9;
      for (let i = 0; i < n; i++) crack(focus.x, focus.y, (i / n) * TAU + rand(-0.3, 0.3), s.maxDist * rand(0.25, 0.55), 0);
      /** @type {Particle[]} */ const dust = [];
      s.shake(0.5, 7);
      s.at(0.55, () => s.shake(1.4, 3));
      s.at(1.3, () => card(s, "Defeat", "fx-crumble", { after: [Object.assign(document.createElement("div"), { className: "fx-rule" })], subDelay: 2.4 }));
      return (/** @type {number} */ t, /** @type {number} */ dt) => {
        const g = ctx.createRadialGradient(w / 2, h * 0.45, 0, w / 2, h * 0.45, Math.max(w, h) * 0.75);
        g.addColorStop(0, "#22252d");
        g.addColorStop(1, "#050608");
        ctx.fillStyle = g;
        ctx.fillRect(0, 0, w, h);
        // Hexes falling are drawn first, under the ground still standing.
        for (const hx of tiles) {
          const k = t - hx.t;
          if (k < 0) continue;
          if (!hx.dusted) {
            hx.dusted = true;
            for (let i = 0; i < 3; i++) dust.push({ x: hx.x + rand(-size, size) * 0.6, y: hx.y + rand(-size, size) * 0.6, vx: rand(-20, 20), vy: rand(-10, 30), life: rand(0.5, 1), max: 1, size: rand(1, 2.6), color: s.dark ? "#8b8478" : "#b7ad98", g: 30, drag: 0.95 });
          }
          const sc = 1 - 0.5 * clamp(k / 1.3);
          const a = 1 - clamp((k - 0.45) / 0.8);
          if (a <= 0) continue;
          ctx.save();
          ctx.translate(hx.x + hx.vx * k, hx.y + hx.vy * k + 0.5 * 1500 * k * k);
          ctx.rotate(hx.spin * k);
          ctx.scale(sc, sc);
          ctx.globalAlpha = a;
          ctx.drawImage(hx.img.c, -hx.img.half, -hx.img.half, hx.img.half * 2, hx.img.half * 2);
          hexPath(ctx, 0, 0, size * 1.03);
          ctx.fillStyle = "rgba(0,0,0," + 0.65 * clamp(k / 0.9) + ")";
          ctx.fill();
          ctx.restore();
        }
        for (const hx of tiles) {
          const k = t - hx.t;
          if (k >= 0) continue;
          const tremble = k > -0.2 ? 1.6 : 0;
          ctx.drawImage(hx.img.c, hx.x - hx.img.half + rand(-1, 1) * tremble, hx.y - hx.img.half + rand(-1, 1) * tremble, hx.img.half * 2, hx.img.half * 2);
        }
        // The cracks grow, then fade as the ground goes.
        const ca = 1 - clamp((t - 0.55) / 0.5);
        if (ca > 0) {
          ctx.lineCap = ctx.lineJoin = "round";
          for (const c of cracks) {
            const grow = clamp((t - c.t0) / 0.45);
            const show = Math.max(1, Math.round(c.pts.length * easeOut(grow)));
            for (const [width, color, off] of /** @type {[number, string, number][]} */ ([[3.2, "rgba(20,14,8," + 0.85 * ca + ")", 0], [1, "rgba(255,255,255," + 0.4 * ca + ")", 1.2]])) {
              ctx.lineWidth = width;
              ctx.strokeStyle = color;
              ctx.beginPath();
              c.pts.slice(0, show).forEach(([x, y], i) => (i ? ctx.lineTo(x + off, y + off) : ctx.moveTo(x + off, y + off)));
              ctx.stroke();
            }
          }
        }
        particles(ctx, dust, dt);
      };
    },

    /** The enemy's colour floods out from the city lost, the board drains of colour, the dark closes in and ash drifts down. */
    overrun(/** @type {any} */ s) {
      const { ctx, w, h, size, focus } = s;
      // The board, on its own layer under the flood, so a CSS filter can drain it.
      const base = s.layer();
      s.root.insertBefore(base.c, s.cv);
      // The page's background goes under the board, so the edges drain with it.
      base.x.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim() || "#888";
      base.x.fillRect(0, 0, w, h);
      base.x.drawImage(s.snap, 0, 0, w, h);
      const speed = s.maxDist / 1.3;
      const tiles = s.hexes.map((/** @type {any} */ hx) => ({ ...hx, t: 0.1 + dist(hx, focus) / speed + rand(0, 0.3) }));
      /** @type {Particle[]} */ const ash = [];
      /** @type {Particle[]} */ const embers = [];
      s.shake(0.4, 6);
      s.at(1.05, () => card(s, "Defeat", "fx-overrun", { subDelay: 1.7 }));
      s.at(1.47, () => s.shake(0.45, 10));
      const edge = mix(s.foe, "#ffffff", 0.35);
      return (/** @type {number} */ t, /** @type {number} */ dt) => {
        const g = easeInOut((t - 0.9) / 1.5);
        base.c.style.filter = "grayscale(" + g + ") brightness(" + (1 - 0.5 * g) + ") contrast(" + (1 + 0.15 * g) + ")";
        ctx.clearRect(0, 0, w, h);
        for (const hx of tiles) {
          const k = (t - hx.t) / 0.4;
          if (k < 0) continue;
          const sc = 0.3 + 0.7 * easeOut(k);
          hexPath(ctx, hx.x, hx.y, size * sc);
          ctx.fillStyle = rgba(s.foe, easeOut(k) * (hx.water ? 0.3 : 0.5) * (1 - 0.45 * g));
          ctx.fill();
          if (k < 1) {
            ctx.lineWidth = 2;
            ctx.strokeStyle = rgba(edge, 0.9 * (1 - k));
            ctx.stroke();
          }
        }
        // The dark closes in from the edges.
        const vg = easeInOut((t - 0.5) / 2);
        const big = Math.hypot(w, h) / 2;
        const vig = ctx.createRadialGradient(w / 2, h * 0.45, big * (0.85 - 0.55 * vg), w / 2, h * 0.45, big);
        vig.addColorStop(0, "rgba(0,0,0,0)");
        vig.addColorStop(1, "rgba(0,0,0," + 0.9 * vg + ")");
        ctx.fillStyle = vig;
        ctx.fillRect(0, 0, w, h);
        ctx.fillStyle = "rgba(0,0,0," + 0.25 * vg + ")";
        ctx.fillRect(0, 0, w, h);
        // Ash falls; a few embers rise.
        if (t > 0.7) {
          if (Math.random() < dt * 55) ash.push({ x: rand(-20, w + 20), y: -8, vx: rand(-12, 12), vy: rand(18, 45), life: rand(5, 9), max: 9, size: rand(0.8, 2.4), color: pick(["#bdbab3", "#8f8b84", "#d8d4cc"]), g: 0, drag: 1 });
          if (Math.random() < dt * 9) embers.push({ x: rand(0, w), y: h + 6, vx: rand(-15, 15), vy: rand(-80, -35), life: rand(2, 4), max: 4, size: rand(1, 2), color: pick(["#ff8a3d", "#ffb347", "#ff5e2b"]), g: 0, drag: 1, flicker: true, glow: true });
        }
        for (const p of ash) p.vx += Math.sin(t * 2 + p.y * 0.05) * 6 * dt;
        particles(ctx, ash, dt);
        ctx.globalCompositeOperation = "lighter";
        particles(ctx, embers, dt);
        ctx.globalCompositeOperation = "source-over";
      };
    },

    /** The board glitches, splits into red, green and blue, tears, and switches off like an old screen. */
    signal(/** @type {any} */ s) {
      const { ctx, cv, w, h, dpr } = s;
      s.root.style.backgroundColor = "#000";
      // The board split into its three colour channels, to draw apart.
      const channels = ["#ff0000", "#00ff00", "#0000ff"].map((c) => {
        const ch = document.createElement("canvas");
        ch.width = s.snap.width;
        ch.height = s.snap.height;
        const x = /** @type {CanvasRenderingContext2D} */ (ch.getContext("2d"));
        x.drawImage(s.snap, 0, 0);
        x.globalCompositeOperation = "multiply";
        x.fillStyle = c;
        x.fillRect(0, 0, ch.width, ch.height);
        x.globalCompositeOperation = "destination-in";
        x.drawImage(s.snap, 0, 0);
        return ch;
      });
      const noise = document.createElement("canvas");
      noise.width = 160;
      noise.height = 100;
      const nx = /** @type {CanvasRenderingContext2D} */ (noise.getContext("2d"));
      const img = nx.createImageData(noise.width, noise.height);
      const lines = document.createElement("canvas");
      lines.width = 1;
      lines.height = 3;
      const lx = /** @type {CanvasRenderingContext2D} */ (lines.getContext("2d"));
      lx.fillStyle = "rgba(0,0,0,.55)";
      lx.fillRect(0, 2, 1, 1);
      const scan = /** @type {CanvasPattern} */ (ctx.createPattern(lines, "repeat"));
      let frame = 0;
      s.at(2.3, () => {
        const c = card(s, "Defeat", "fx-glitch");
        const text = "> signal lost" + (s.sub ? " · " + s.sub.toLowerCase() : "");
        const caret = Object.assign(document.createElement("span"), { className: "fx-caret", textContent: "█" });
        // The rest of the line is there but hidden, so the line doesn't move as it is typed.
        const typed = document.createElement("span"), rest = document.createElement("span");
        rest.style.visibility = "hidden";
        rest.textContent = text;
        c.sub.textContent = "";
        c.sub.append(typed, caret, rest);
        let i = 0;
        const tick = setInterval(() => {
          if (!c.sub.isConnected || i >= text.length) return clearInterval(tick);
          typed.textContent = text.slice(0, ++i);
          rest.textContent = text.slice(i);
        }, 38);
      });
      return (/** @type {number} */ t) => {
        frame++;
        ctx.globalCompositeOperation = "source-over";
        ctx.fillStyle = "#000";
        ctx.fillRect(0, 0, w, h);
        if (t < 1.4) {
          const I = 0.12 + 0.88 * easeIn(t / 1.4) + (Math.random() < 0.08 ? 0.5 : 0);
          const dx = (1.5 + 16 * I * Math.random()) * (Math.random() < 0.5 ? -1 : 1);
          const roll = Math.random() < 0.05 * I ? rand(-40, 40) : 0;
          ctx.globalCompositeOperation = "lighter";
          ctx.drawImage(channels[0], -dx, roll, w, h);
          ctx.drawImage(channels[1], 0, roll, w, h);
          ctx.drawImage(channels[2], dx, roll + (Math.random() < 0.3 ? 2 : 0), w, h);
          ctx.globalCompositeOperation = "source-over";
          // Tears: bands of the picture slide sideways.
          const tears = Math.floor(I * 9 * Math.random());
          for (let i = 0; i < tears; i++) {
            const y = rand(0, h), bh = rand(3, 34), off = rand(-70, 70) * I;
            ctx.drawImage(cv, 0, y * dpr, cv.width, bh * dpr, off, y, w, bh);
          }
          if (Math.random() < 0.3 * I) {
            ctx.fillStyle = rgba(pick([s.foe, "#00e5ff", "#ff2bd6", "#ffffff"]), rand(0.3, 0.7));
            ctx.fillRect(rand(0, w), rand(0, h), rand(20, 160), rand(4, 22));
          }
          if (frame % 2 === 0) {
            for (let i = 0; i < img.data.length; i += 4) {
              const n = Math.random() * 255;
              img.data[i] = img.data[i + 1] = img.data[i + 2] = n;
              img.data[i + 3] = 255;
            }
            nx.putImageData(img, 0, 0);
          }
          ctx.globalAlpha = 0.05 + 0.3 * I * I;
          ctx.imageSmoothingEnabled = false;
          ctx.drawImage(noise, 0, 0, w, h);
          ctx.imageSmoothingEnabled = true;
          ctx.globalAlpha = 1;
        } else if (t < 1.8) {
          // The picture squeezes to a bright line…
          const k = easeIn((t - 1.4) / 0.4);
          ctx.save();
          ctx.translate(w / 2, h / 2);
          ctx.scale(1 + 0.06 * k, Math.max(0.004, 1 - k));
          ctx.drawImage(s.snap, -w / 2, -h / 2, w, h);
          ctx.fillStyle = "rgba(255,255,255," + 0.95 * k + ")";
          ctx.fillRect(-w / 2, -h / 2, w, h);
          ctx.restore();
        } else if (t < 2.05) {
          // …that shrinks to a dot…
          const k = easeInOut((t - 1.8) / 0.25);
          const lw = (w * 1.06) * (1 - k) + 4;
          ctx.shadowColor = "#bff";
          ctx.shadowBlur = 24;
          ctx.fillStyle = "#fff";
          ctx.fillRect(w / 2 - lw / 2, h / 2 - 1.5, lw, 3);
          ctx.shadowBlur = 0;
        } else if (t < 2.6) {
          // …that fades.
          const k = (t - 2.05) / 0.55;
          ctx.shadowColor = "#bff";
          ctx.shadowBlur = 30 * (1 - k);
          ctx.fillStyle = "rgba(255,255,255," + (1 - k) + ")";
          ctx.beginPath();
          ctx.arc(w / 2, h / 2, 3, 0, TAU);
          ctx.fill();
          ctx.shadowBlur = 0;
        }
        ctx.fillStyle = scan;
        ctx.globalAlpha = 0.6;
        ctx.fillRect(0, 0, w, h);
        ctx.globalAlpha = 1;
      };
    },
  };

  /** The words for each show, for menus. */
  const NAMES = {
    win: { conquest: "Conquest", fireworks: "Fireworks", crown: "Crown" },
    lose: { crumble: "Crumble", overrun: "Overrun", signal: "Signal lost" },
  };

  /**
   * Ends the show now, or fades it out.
   * @param {boolean} [now]
   */
  function stop(now) {
    const c = current;
    if (!c) return;
    current = null;
    c.s.dead = true;
    cancelAnimationFrame(c.raf);
    document.removeEventListener("keydown", c.onKey, true);
    if (now) c.s.root.remove();
    else {
      c.s.root.classList.add("fx-out");
      setTimeout(() => c.s.root.remove(), 460);
    }
    c.done();
  }

  /**
   * Plays a show over the board. Returns a promise that settles when it
   * ends: on a click, on Escape, or after `hold` seconds if given.
   * @param {"win" | "lose"} kind
   * @param {string} [style] one of NAMES[kind]; the first if not given
   * @param {{you: number, focus?: number[], sub?: string, hold?: number}} [opts]
   */
  function play(kind, style, opts = { you: 1 }) {
    stop(true);
    addStyles();
    const shows = /** @type {any} */ (kind === "win" ? WIN : LOSE);
    const name = style && shows[style] ? style : Object.keys(shows)[0];
    const s = /** @type {any} */ (setup(opts));
    /** @type {(t: number, dt: number) => void} */
    let draw;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      s.root.style.backgroundColor = "rgba(8,10,20,.55)";
      card(s, kind === "win" ? "Victory" : "Defeat", "fx-plain", { subDelay: 0.3 });
      draw = () => {};
    } else draw = shows[name](s);
    return new Promise((resolve) => {
      const c = { s, raf: 0, done: resolve, onKey: (/** @type {KeyboardEvent} */ e) => e.key === "Escape" && (e.stopPropagation(), stop()) };
      current = c;
      s.root.addEventListener("click", () => current === c && stop());
      document.addEventListener("keydown", c.onKey, true);
      const t0 = performance.now();
      let last = t0;
      const tick = (/** @type {number} */ now) => {
        if (s.dead) return;
        // A frame's time can be a little before the show began.
        const t = Math.max(0, (now - t0) / 1000);
        const dt = clamp((now - last) / 1000, 0, 0.05);
        last = now;
        s.now = t;
        for (let i = s.timers.length - 1; i >= 0; i--) {
          if (s.timers[i].t <= t) s.timers.splice(i, 1)[0].fn();
        }
        let dx = 0, dy = 0;
        s.shakes = s.shakes.filter((/** @type {any} */ k) => t - k.t0 < k.dur);
        for (const k of s.shakes) {
          const a = k.amp * Math.pow(1 - (t - k.t0) / k.dur, 2);
          dx += rand(-a, a);
          dy += rand(-a, a);
        }
        s.root.style.transform = dx || dy ? "translate(" + dx.toFixed(1) + "px," + dy.toFixed(1) + "px)" : "";
        try {
          draw(t, dt);
        } catch (e) {
          // A show that breaks must not leave the board covered.
          console.error(e);
          return stop(true);
        }
        if (opts.hold && t > opts.hold) return stop();
        c.raf = requestAnimationFrame(tick);
      };
      c.raf = requestAnimationFrame(tick);
    });
  }

  /** @type {any} */ (window).BitbathEndFx = { play, stop, names: NAMES };
})();
