/* global BitbathLessons, BitbathKit */
"use strict";

// Only the lesson picker, guidance and completion state belong to the tutorial.
// Game and the viewer own the board, selection, inspector, orders and effects.
window.openTutorial = async function ({ Game, quickOrders, setTray, activate }) {
  const V = window.bitbathViewer;
  const { $, state: v } = V;
  const { lessons } = BitbathLessons;
  const params = new URLSearchParams(location.search);
  const league = params.get("league") === "fast" ? "fast" : "minute";
  const arena = $("arena");
  const header = arena.querySelector("header");
  const layout = arena.querySelector(".game-layout");
  const completed = new Set();
  const progressKey = "bitbath.tutorial";
  try {
    for (const id of JSON.parse(localStorage.getItem(progressKey) || "[]")) completed.add(id);
  } catch { /* Storage is optional. */ }

  header.querySelector(".brand").href = "index.html?league=" + league;
  header.querySelector(".brand").after(V.el("strong", "Islets tutorial", "tutorial-name"));
  const exit = V.el("a", "Exit tutorial ×", "tutorial-exit");
  exit.href = "index.html?league=" + league;
  header.append(exit);
  const nav = document.createElement("nav");
  nav.id = "lessons";
  nav.setAttribute("aria-label", "Tutorial lessons");
  layout.before(nav);
  $("game").insertAdjacentHTML("beforebegin", `
    <section id="lesson-copy" aria-live="polite" aria-atomic="true">
      <div id="counter"></div>
      <h1 id="lesson-title"></h1>
      <p id="goal"></p>
      <p id="instruction"></p>
    </section>`);
  $("game").insertAdjacentHTML("afterend", `
    <div id="lesson-controls">
      <button id="retry">↻ Retry</button>
      <button id="lesson-next"></button>
      <a id="lesson-play" class="primary" hidden>Play Islets</a>
    </div>`);
  $("board").insertAdjacentHTML("beforeend", `
    <span id="cue" aria-hidden="true" hidden></span>
    <svg id="destination" viewBox="0 0 48 48" aria-hidden="true" hidden>
      <path d="M10 42V6m-5 36h12" stroke="#253442" stroke-width="4" stroke-linecap="round"/>
      <path d="M12 7Q20 2 26 7T42 7V26Q34 31 26 26T12 26Z" fill="#255cbb" stroke="white" stroke-width="2"/>
    </svg>`);
  $("lesson-play").href = "play.html?map=islets&league=" + league;
  $("canvas").setAttribute("aria-describedby", "instruction");
  const next = $("lesson-next");
  const begin = BitbathLessons.trainer(await V.engine());
  const same = (a, b) => a && b && !BitbathKit.distance(a, b);

  class PracticeGame extends Game {
    constructor(index, setup) {
      super(1, {}, "Opponent");
      this.index = index;
      this.lesson = lessons[index];
      this.world = new BitbathKit.World(setup);
      this.frame = { center: [2, 2], columns: 6, rows: 4.25 };
      this.busy = false;
      this.touch = matchMedia("(pointer: coarse)").matches;
    }

    myTurn() { return !this.result && super.myTurn(); }
    get hasFlag() { return this.lesson.id === "move" || this.lesson.id === "sail"; }

    // Give the normal selection logic only the subject of this lesson.
    // Passenger selection still goes through the ship's manifest.
    select(sel) {
      if (!this.myTurn()) return;
      if (sel) {
        const passenger = this.task.landing && this.kit.view.units.get(sel.unit)?.carrier === this.task.unitId;
        if (sel.group || !same(sel.hex, this.task.origin) || (!passenger && sel.unit !== (this.task.unitId ?? null))) {
          // A tap on the city under a unit may have collapsed its inspector.
          this.render();
          return this.hint();
        }
      }
      super.select(sel);
    }

    transportSelection(ids, mine) {
      const manifest = super.transportSelection(ids, mine && this.task?.landing);
      if (manifest) for (const i of manifest.sites.keys()) {
        if (i !== this.world.index(this.task.target)) manifest.sites.delete(i);
      }
      return manifest;
    }

    click(hex, x, y, input) {
      if (!this.myTurn()) return;
      this.touch = input === "tap" && !V.compact.matches;
      if (same(hex, this.task.origin)) {
        if (input === "order") return this.hint();
        return super.click(hex, x, y, input);
      }
      if (!this.sel || !same(hex, this.task.target)) return this.hint();
      if (input === "select" && !this.manifest?.picked.length) return this.hint();
      if (input === "tap" && this.lesson.id === "board") {
        if (V.compact.matches && !this.touchMove) return this.hint();
        // Wide touch screens have no Move button to target a friendly unit.
        if (!V.compact.matches) input = "order";
      }
      super.click(hex, x, y, input);
    }

    order(line) {
      if (line !== this.task.order) return this.hint();
      return super.order(line);
    }

    // Other tiles still describe the terrain, but suggesting a route to
    // them would advertise an order the lesson won't accept.
    hoverLines(q, r) {
      return same([q, r], this.task?.target) ? super.hoverLines(q, r) : [];
    }

    key(event) {
      if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing || event.repeat || !this.myTurn()) return;
      if (event.key === "Escape" || event.key.toUpperCase() === this.task.key) return super.key(event);
      if (!["Enter", " ", "n", "N"].includes(event.key)) return;
      event.preventDefault();
      if (!this.sel) {
        this.select({ hex: this.task.origin, unit: this.task.unitId ?? null });
      } else if (event.key.toUpperCase() === "N") {
        return;
      } else if (this.control) {
        this.control.click();
      } else if (this.task.target) {
        this.click(this.task.target, ...V.center(...this.task.target), "order");
      }
    }

    hint() {
      if (!matchMedia("(prefers-reduced-motion: reduce)").matches) $("instruction").animate({ opacity: [1, .35, 1] }, 330);
    }

    render() {
      this.turn = v.replay.turns.at(-1);
      this.task ??= BitbathLessons.objective(this.lesson, this.kit);
      const task = this.task;
      if (!this.result && this.turn.orders.at(-1) === task.order && v.pos === v.steps && !this.marching) {
        const reply = v.info.results.at(-1);
        if (reply?.startsWith("OK")) {
          this.result = task.result(this.kit.view);
          completed.add(this.lesson.id);
          try { localStorage.setItem(progressKey, JSON.stringify([...completed])); } catch { /* Private browsing. */ }
          this.sel = this.manifest = null;
        }
      }
      const done = !!this.result;
      const last = this.index === lessons.length - 1;
      const picked = !!this.manifest?.picked.length;
      const compact = V.compact.matches;
      const verb = compact || this.touch ? "Tap" : picked ? "Click" : "Right-click";
      const boarding = compact && this.lesson.id === "board";
      const needsButton = task.button && !picked;
      arena.classList.toggle("lesson-done", done);
      arena.classList.toggle("tap-to-board", boarding);
      $("counter").textContent = done ? (last && lessons.every(l => completed.has(l.id)) ? "Tutorial complete" : "Lesson complete")
        : "Lesson " + (this.index + 1) + " of " + lessons.length;
      $("lesson-title").textContent = this.result?.title || this.lesson.title;
      $("goal").textContent = this.result?.tip || task.goal;
      const instruction = $("instruction");
      instruction.hidden = done;
      if (!this.sel) instruction.textContent = "Select your red " + task.piece + ".";
      else if (needsButton) instruction.textContent = "Choose “" + task.button + "”.";
      else if (boarding) instruction.textContent = "Tap Move, then tap the transport.";
      else instruction.textContent = verb + " " + task.aim + ".";

      // Use the actual inspector and phone shortcuts. Only expose commands
      // relevant to the exercise. No full-match menus, tasks or end turn.
      // Show the read-only passenger list until the landing lesson.
      this.renderSelection(this.myTurn() && (!this.manifest || task.landing));
      this.control = null;
      if (compact) quickOrders(this);
      const shortcuts = compact && !needsButton && !picked;
      $("game").classList.toggle("with-shortcuts", shortcuts);
      setTray(shortcuts ? "" : "units");
      $("game").hidden = !this.sel || done;
      if (needsButton && this.sel) {
        this.control = task.landing ? $("selection").querySelector(".landing-order .primary") :
          $("selection").querySelector('[aria-keyshortcuts="' + task.key + '"]');
        for (const b of $("selection").querySelectorAll(".sel-acts button, .sel-build button")) {
          b.disabled = b !== this.control;
        }
        this.control?.classList.add("lesson-action");
      }
      $("cue").hidden = !done && !!this.sel && (needsButton || picked);
      $("cue").textContent = this.result?.label || (this.sel ? verb : "Select");
      $("destination").toggleAttribute("hidden", done || !this.hasFlag);
      next.hidden = last;
      next.classList.toggle("primary", done);
      next.textContent = done ? "Next lesson →" : "Skip →";
      $("lesson-play").hidden = !last || !done;
      Array.from(nav.children).forEach((button, i) => {
        const complete = completed.has(lessons[i].id);
        button.setAttribute("aria-current", i === this.index ? "step" : "false");
        button.setAttribute("aria-label", (i + 1) + ". " + lessons[i].name + (complete ? ", completed" : ""));
        button.classList.toggle("complete", complete);
        button.firstElementChild.textContent = complete ? "✓" : i + 1;
      });
      if (done && document.activeElement === $("canvas")) (last ? $("lesson-play") : next).focus({ preventScroll: true });
    }

    // A ship's range would outline the islands. For attacks the normal
    // target marker is enough, since the enemy is already in range.
    drawReach(ctx, t) {
      if (!this.manifest?.sailing && !this.targets.length) super.drawReach(ctx, t);
    }

    drawUnder(ctx) {
      // Preview the one crossing even on touch screens. When landing,
      // the passenger picker supplies the shore marker instead.
      const target = this.task?.target;
      let destination = same(v.hover, target) ? target : null;
      if (this.manifest?.sailing) destination = this.task.landing ? null : target;
      super.drawUnder(ctx, destination, this.hasFlag ? .3 : 0);
    }

    drawOver(ctx) {
      super.drawOver(ctx);
      if (!this.task) return;
      const { origin, target } = this.task;
      const hex = target && (this.sel || this.result) ? target : origin;
      const [x, y] = V.center(...hex);
      const s = v.geo.size;
      const cue = $("cue");
      cue.style.left = x + "px";
      cue.style.top = y - s * 1.08 + "px";
      const flag = $("destination");
      if (!flag.hasAttribute("hidden")) {
        const [fx, fy] = V.center(...target);
        flag.style.left = fx + "px";
        flag.style.top = fy + "px";
        flag.style.width = s + "px";
      }
    }
  }

  function showCurrentStep() {
    const step = nav.querySelector('[aria-current="step"]');
    if (step) nav.scrollLeft = step.offsetLeft + (step.offsetWidth - nav.clientWidth) / 2;
  }
  new ResizeObserver(showCurrentStep).observe(nav);

  let opening = false;
  async function start(index) {
    if (opening) return;
    opening = true;
    try {
      const { header, turns } = begin(lessons[index]);
      const game = new PracticeGame(index, header.setup);
      if (!await V.openLive(header, game, turns)) throw new Error($("error").textContent);
      activate(game);
      showCurrentStep();
      const url = new URL(location.href);
      url.searchParams.set("lesson", game.lesson.id);
      history.replaceState(null, "", url);
      document.title = game.lesson.title + " · Islets tutorial | Bitbath";
      $("canvas").focus({ preventScroll: true });
    } finally {
      opening = false;
    }
  }

  lessons.forEach((lesson, i) => {
    const button = V.el("button", "");
    button.append(V.el("b", String(i + 1)), V.el("span", lesson.name));
    button.onclick = () => start(i);
    nav.append(button);
  });
  $("retry").onclick = () => start(v.play.index);
  next.onclick = () => start(v.play.index + 1);
  await start(Math.max(0, lessons.findIndex(lesson => lesson.id === params.get("lesson"))));
};
