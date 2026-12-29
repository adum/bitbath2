/* global BitbathEngine, BitbathLessons, BitbathPieces, BitbathSounds */
"use strict";

(() => {
  const $ = id => document.getElementById(id);
  const { lessons } = BitbathLessons;
  const params = new URLSearchParams(location.search);
  const league = params.get("league") === "fast" ? "fast" : "minute";
  $("exit").href = document.querySelector(".brand").href = "index.html?league=" + league;
  $("play").href = "play.html?map=islets&league=" + league;

  const completed = new Set();
  const progressKey = "bitbath.tutorial";
  try {
    for (const id of JSON.parse(localStorage.getItem(progressKey) || "[]")) completed.add(id);
  } catch { /* Progress is optional. */ }

  const colors = ["#91918b", "#d64541", "#2f6fde"];
  const terrain = { ".": "#eee6bd", f: "#aacd8e", h: "#debc84", C: "#fff2d7", R: "#f4d170" };
  const compact = matchMedia("(max-width: 800px), (max-width: 960px) and (max-height: 540px)");
  const origin = $("origin"), target = $("target"), action = $("action"), next = $("next");
  let begin, index, game, selected, passengersPicked, result, touch, keyboard;

  function svg(name, attrs) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", name);
    for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
    return el;
  }

  // Same axial hex layout as the play board. Fit just the lesson's island
  // in the SVG view box, keeping the interactive pieces as native buttons.
  function drawIsland() {
    const { world, view } = game;
    const land = $("land"), coast = $("coast");
    land.replaceChildren();
    coast.replaceChildren();
    const tiles = [];
    for (let r = 1; r <= 3; r++) {
      for (let col = 0; col < world.width; col++) {
        const ch = world.rows[r][col];
        if (ch !== "~") tiles.push({ ch, hex: world.hex(r * world.width + col), x: col + (r % 2) / 2 });
      }
    }
    const xs = tiles.map(tile => tile.x);
    const mid = (Math.min(...xs) + Math.max(...xs)) / 2;
    const point = ([q, r]) => [(q + r / 2 - mid) * 100, (r - 2) * 50 * Math.sqrt(3)];
    $("ocean").setAttribute("transform", "translate(" + (-mid * 100) + " 0)");
    for (const { ch, hex } of tiles) {
      const transform = "translate(" + point(hex) + ")";
      coast.append(svg("use", { href: "#hex", transform }));
      const tile = svg("g", { transform });
      land.append(tile);
      tile.append(svg("use", { href: "#hex", fill: terrain[ch], stroke: "#b1a884", "stroke-width": 1.6 }));
      const occupied = view.unitsAt(hex).length > 0;
      if (ch === "C") {
        const city = view.cityAt(hex);
        const stroke = colors[city.owner];
        tile.append(svg("use", { href: "#hex", stroke, fill: "none", "stroke-width": 8, transform: "scale(.88)" }));
        if (!occupied) tile.append(svg("use", { href: "#house", stroke, transform: "scale(1.25)" }));
      } else if (ch === "R") {
        if (!occupied) tile.append(svg("use", { href: "#wheat", transform: "scale(1.1)" }));
      } else if (ch === ".") {
        tile.append(svg("use", { href: "#grass", x: -25, y: 16 }), svg("use", { href: "#grass", x: 22, y: -18 }));
      } else {
        tile.append(svg("use", { href: ch === "f" ? "#forest" : "#hill" }));
      }
    }
    function position(el, hex) {
      const [x, y] = point(hex);
      el.style.left = (50 + 100 * x / 530) + "%";
      el.style.top = (50 + 100 * y / 376) + "%";
    }
    function token(el, unit) {
      el.replaceChildren();
      el.classList.toggle("ship", !!unit && world.unitTypes[unit.type].naval);
      el.classList.toggle("aboard", !!unit?.carrier);
      if (!unit) return;
      const type = world.unitTypes[unit.type];
      el.append(BitbathPieces.icon(type, colors[unit.owner], 84));
      if (type.transport) {
        const riders = view.passengers(unit);
        const badge = document.createElement("span");
        badge.className = "place";
        if (riders.length) {
          badge.append(BitbathPieces.icon(world.unitTypes[riders[0].type], colors[unit.owner], 17), riders.length + " aboard");
        } else badge.textContent = "Transport";
        el.append(badge);
      }
      // A token would cover the field or city symbol. Identify the ground
      // below the piece when it's part of the objective.
      const city = view.cityAt(unit.hex), site = view.siteAt(unit.hex);
      if (site || (city && game.button)) {
        const place = document.createElement("span");
        place.className = "place";
        const icon = svg("svg", { viewBox: site ? "-28 -28 56 56" : "-20 -20 40 40", "aria-hidden": true });
        icon.append(svg("use", { href: site ? "#wheat" : "#house", stroke: colors[city?.owner || 0] }));
        place.append(icon, site ? "Wheat field" : city.owner ? "Your city" : "Neutral city");
        el.append(place);
      }
      if (unit.hp < type.max_hp) {
        const hp = document.createElement("span");
        hp.className = "health";
        hp.textContent = unit.hp + " HP";
        el.append(hp);
      }
    }
    const unit = game.unitId ? view.units.get(game.unitId) : view.unitsAt(game.origin)[0];
    position(origin, unit?.hex || game.origin);
    token(origin, unit);
    // A target can be a friendly ship, an enemy, or the passenger that
    // just landed. Riders are shown on the ship until they step ashore.
    const other = game.target && view.unitsAt(game.target).find(u => !u.carrier && u !== unit);
    target.hidden = !game.target || !!(result && !other);
    if (game.target) {
      position(target, game.target);
      token(target, other);
      if (game.landing && !result) {
        target.append($("landing-marker").content.cloneNode(true));
      } else if (!other && !result) {
        const flag = svg("svg", { viewBox: "0 0 48 48", "aria-hidden": true });
        flag.append(svg("path", { d: "M10 42V6m-5 36h12", stroke: "#253442", "stroke-width": 4, "stroke-linecap": "round" }),
          svg("path", { d: "M12 7Q20 2 26 7T42 7V26Q34 31 26 26T12 26Z", fill: "#255cbb", stroke: "white", "stroke-width": 2 }));
        target.append(flag);
      }
    }
    $("route").setAttribute("d", game.target && !other && !game.landing && !result ? "M" + point(game.origin) + "L" + point(game.target) : "");
  }

  function render() {
    const lesson = lessons[index], last = index === lessons.length - 1;
    const done = !!result;
    const verb = keyboard ? "Activate" : touch || compact.matches ? "Tap" : passengersPicked ? "Click" : "Right-click";
    if (game.landing) target.hidden = !passengersPicked;
    $("lesson").classList.toggle("done", done);
    $("lesson").classList.toggle("selected", selected && !done);
    $("lesson").classList.toggle("landing", passengersPicked);
    $("counter").textContent = done ? (last && lessons.every(l => completed.has(l.id)) ? "Tutorial complete" : "Lesson complete")
      : "Lesson " + (index + 1) + " of " + lessons.length;
    $("title").textContent = result?.title || lesson.title;
    $("goal").textContent = result?.tip || game.goal;
    $("steps").hidden = done;
    $("select").textContent = "Select your red " + game.piece + ".";
    action.hidden = done || !selected || !game.button || passengersPicked;
    const instruction = $("order").firstElementChild;
    instruction.hidden = !action.hidden;
    instruction.textContent = passengersPicked ? "Infantry selected." : game.button ? "Choose “" + game.button + "”." : verb + " " + game.aim + ".";
    $("landing").hidden = !passengersPicked;
    if (passengersPicked) $("landing").textContent = verb + " " + game.aim + ".";
    if (!action.hidden) {
      action.textContent = game.button;
      action.removeAttribute("aria-keyshortcuts");
      if (game.key) {
        const key = document.createElement("kbd");
        key.textContent = game.key;
        key.setAttribute("aria-hidden", "true");
        action.setAttribute("aria-keyshortcuts", game.key);
        action.append(key);
      }
    }
    const place = origin.querySelector(".place");
    origin.setAttribute("aria-label", "Your red " + game.piece + (place ? " · " + place.textContent : ""));
    origin.setAttribute("aria-pressed", String(selected));
    if (game.target) target.setAttribute("aria-label", done && game.landing ? "Infantry on shore" : game.aim);
    origin.disabled = target.disabled = done;
    const focus = selected && game.target ? target : origin;
    const cue = $("cue");
    cue.hidden = !action.hidden;
    cue.textContent = result?.label || (selected ? verb : "Select");
    cue.style.left = focus.style.left;
    next.hidden = last;
    next.classList.toggle("primary", done);
    next.firstElementChild.textContent = done ? "Next lesson" : "Skip";
    $("play").hidden = !last || !done;
    Array.from($("lessons").children).forEach((button, i) => {
      const complete = completed.has(lessons[i].id);
      button.setAttribute("aria-current", i === index ? "step" : "false");
      button.setAttribute("aria-label", (i + 1) + ". " + lessons[i].name + (complete ? ", completed" : ""));
      button.classList.toggle("complete", complete);
      button.firstElementChild.textContent = complete ? "✓" : i + 1;
    });
  }

  function start(i) {
    index = i;
    game = begin(lessons[i]);
    selected = false;
    passengersPicked = false;
    result = null;
    touch = matchMedia("(pointer: coarse)").matches;
    keyboard = false;
    drawIsland();
    render();
    if (document.querySelector(":focus-visible")) origin.focus({ preventScroll: true });
  }

  function finish() {
    if (!selected || result || (game.landing && !passengersPicked)) return;
    result = game.act();
    completed.add(lessons[index].id);
    try { localStorage.setItem(progressKey, JSON.stringify([...completed])); } catch { /* Private browsing. */ }
    drawIsland();
    render();
    if (keyboard) (next.hidden ? $("play") : next).focus({ preventScroll: true });
    if ($("sound").getAttribute("aria-pressed") === "true") BitbathSounds.play(lessons[index].sound);
  }

  function hint() {
    if (result) return;
    if (!selected) $("select").textContent = "First, select your red " + game.piece + ".";
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const el = action.hidden ? $("cue") : action;
    el.animate({ opacity: [1, .35, 1] }, 340);
  }

  origin.onclick = event => {
    selected = true;
    touch = event.pointerType === "touch" || event.pointerType === "pen" || (!event.pointerType && matchMedia("(pointer: coarse)").matches);
    keyboard = !event.detail;
    render();
    const control = action.hidden ? target : action;
    if (keyboard) control.focus({ preventScroll: true });
  };
  target.onclick = event => {
    if (!selected) return hint();
    if (passengersPicked || compact.matches || touch || !event.detail || event.metaKey || event.pointerType === "touch" || event.pointerType === "pen") finish();
    else {
      target.focus({ preventScroll: true });
      $("order").firstElementChild.textContent = "Use the right mouse button on " + game.aim + ", or press Enter.";
      hint();
    }
  };
  $("board").oncontextmenu = event => {
    event.preventDefault();
    if (selected && target.contains(event.target)) finish();
    else hint();
  };
  $("board").onclick = event => { if (!event.target.closest("button")) hint(); };
  action.onclick = event => {
    if (!game.landing) return finish();
    // As in Play, "Land passengers" selects the riders. Only choosing a
    // landing arrow gives them a movement order.
    passengersPicked = true;
    keyboard = !event.detail;
    render();
    if (keyboard) target.focus({ preventScroll: true });
  };
  $("retry").onclick = () => start(index);
  next.onclick = () => start(index + 1);
  $("sound").hidden = BitbathSounds.volume() === 0;
  $("sound").onclick = () => {
    const sound = $("sound");
    sound.setAttribute("aria-pressed", String(sound.getAttribute("aria-pressed") !== "true"));
  };
  document.addEventListener("keydown", event => {
    if (!selected || result || event.altKey || event.ctrlKey || event.metaKey || event.isComposing || event.repeat) return;
    if (event.key === "Escape") start(index);
    else if (event.key.toUpperCase() === game.key) finish();
    else return;
    event.preventDefault();
  });
  compact.onchange = () => { if (game) render(); };

  BitbathEngine.create().then(engine => {
    begin = BitbathLessons.trainer(engine);
    lessons.forEach((lesson, i) => {
      const button = document.createElement("button");
      const name = document.createElement("span");
      name.textContent = lesson.name;
      button.append(document.createElement("b"), name);
      button.onclick = () => start(i);
      $("lessons").append(button);
    });
    const requested = lessons.findIndex(lesson => lesson.id === params.get("lesson"));
    start(requested < 0 ? 0 : requested);
    $("status").hidden = true;
    $("lesson").hidden = false;
  }).catch(error => {
    $("status").textContent = "The tutorial couldn’t start. Reload the page to try again.";
    console.error(error);
  });
})();
