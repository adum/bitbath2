/* global BitbathLeagues */
"use strict";

// Keep one description per type, shared by filters, table rows and profiles.
// Putting it outside the tables keeps it visible in scrolling opponent lists.
const TypeTips = (() => {
  const L = BitbathLeagues;
  const turns = {
    human: {
      steps: ["Player", "No timer", "Gives orders"],
      caption: "A person plays at their own pace. Against a bot, only the human’s rating changes.",
    },
    code: {
      steps: ["Source code", "Runs solo", "Gives orders"],
      caption: "The program plays without live AI help. Its author can update it between games.",
    },
    agent: {
      steps: ["AI plans", "Runs code", "Gives orders"],
      caption: "The AI writes its own code. It can refine both the code and its strategy between games.",
    },
    "coding-eval": {
      steps: ["Timed AI build", "Bot runs", "Gives orders"],
      caption: "The AI can practice only against reference bots. Its finished program plays alone.",
    },
    "reasoning-eval": {
      steps: ["Reads board", "AI reasons", "Gives orders"],
      caption: "The AI chooses moves directly. It can’t write or run code to check them.",
    },
    reference: {
      steps: ["Known bot", "Plays a game", "Rating fixed"],
      caption: "A bot of known strength gives everyone a consistent opponent.",
    },
  };
  let active, pinned, timer;

  function close() {
    clearTimeout(timer);
    if (active) {
      active.tip.hidden = true;
      active.trigger.removeAttribute("data-tip-open");
      active = null;
    }
    pinned = false;
  }

  function leave() {
    clearTimeout(timer);
    // Let the pointer cross the gap to the explanation itself.
    if (!pinned && active) timer = setTimeout(close, 160);
  }

  function rating(type) {
    const fixed = L.fixed(type);
    const kind = document.createElement("span");
    kind.className = "type-rating";
    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.setAttribute("viewBox", "0 0 20 18");
    icon.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(icon.namespaceURI, "path");
    path.setAttribute("d", fixed
      ? "M5 7h10v9H5zM7 7V5a3 3 0 0 1 6 0v2m-3 4v1"
      : "M1 14l6-6 4 4 7-8m-6 0h6v6");
    icon.append(path);
    kind.append(fixed ? "Benchmark · " : "Competitor · ", icon,
      type === "reasoning-eval" ? "Fixed after calibration" : fixed ? "Fixed rating" : "Dynamic rating");
    return kind;
  }

  function diagram(type) {
    const turn = document.createElement("div");
    turn.className = "type-turn";
    const image = document.createElement("img");
    image.alt = "";
    image.src = "type-turns.svg#" + type;
    turn.append(image);
    for (const step of turns[type].steps) {
      const label = document.createElement("span");
      label.textContent = step;
      turn.append(label);
    }
    return turn;
  }

  function description(type) {
    const id = "type-tip-" + type;
    const existing = document.getElementById(id);
    if (existing) return existing;
    const [name, explanation] = L.types[type];
    const tip = document.createElement("div");
    tip.id = id;
    tip.className = "type-tip";
    tip.setAttribute("role", "tooltip");
    tip.hidden = true;
    const title = document.createElement("strong");
    title.textContent = name;
    title.setAttribute("aria-hidden", "true");
    const kind = rating(type);
    // Read the complete rule once instead of announcing each diagram label.
    tip.setAttribute("aria-label", kind.textContent + ". " + explanation);
    tip.append(title, kind, diagram(type), turns[type].caption);
    tip.onpointerenter = () => clearTimeout(timer);
    tip.onpointerleave = leave;
    document.body.append(tip);
    return tip;
  }

  function show(trigger, tip) {
    close();
    if (!trigger.getClientRects().length) return;
    active = { trigger, tip };
    trigger.setAttribute("data-tip-open", "");
    tip.style.width = "";
    tip.hidden = false;
    const { clientWidth: vw, clientHeight: vh } = document.documentElement;
    const option = trigger.closest(".filter-option");
    const box = (option || trigger).getBoundingClientRect();
    let { offsetWidth: width, offsetHeight: height } = tip;
    const edge = 10, gap = 9;
    const clamp = (value, size, margin) => Math.max(margin, Math.min(value, size - margin));
    const above = box.top - gap - height >= edge;
    const below = box.bottom + gap + height <= vh - edge;
    // On desktop keep the other filters clear so people can scan down the list.
    // On short screens the three steps can still fit beside the trigger.
    const rightSpace = vw - box.right - gap - edge;
    const sideSpace = Math.max(rightSpace, box.left - gap - edge);
    const fitBeside = !above && !below && sideSpace >= 220;
    let top, left, point;
    if ((option && vw > 800 && rightSpace >= width) || fitBeside) {
      if (sideSpace < width) {
        width = Math.floor(sideSpace);
        tip.style.width = width + "px";
        height = tip.offsetHeight;
      }
      const right = rightSpace >= width;
      const center = box.top + box.height / 2;
      top = clamp(center - height / 2, vh - height, edge);
      left = right ? box.right + gap : box.left - width - gap;
      point = clamp(center - top, height, 16);
      tip.dataset.side = right ? "right" : "left";
    } else {
      const origin = trigger.getBoundingClientRect();
      const center = origin.left + origin.width / 2;
      const over = above || (!below && box.top > vh - box.bottom);
      top = clamp(over ? box.top - height - gap : box.bottom + gap, vh - height, edge);
      left = clamp(center - width / 2, vw - width, edge);
      point = clamp(center - left, width, 16);
      tip.dataset.side = over ? "above" : "below";
    }
    tip.style.left = left + "px";
    tip.style.top = top + "px";
    tip.style.setProperty("--point", point + "px");
  }

  function attach(trigger, type, toggle = false) {
    const tip = description(type);
    trigger.setAttribute("aria-describedby", tip.id);
    trigger.onpointerenter = event => {
      if (event.pointerType === "touch" || pinned) return;
      clearTimeout(timer);
      if (active?.trigger !== trigger) timer = setTimeout(() => show(trigger, tip), 280);
    };
    trigger.onpointerleave = leave;
    trigger.onfocus = () => {
      if (trigger.matches(":focus-visible")) show(trigger, tip);
    };
    trigger.onblur = () => { if (active?.trigger === trigger) close(); };
    if (toggle) trigger.onclick = () => {
      if (active?.trigger === trigger && pinned) return close();
      show(trigger, tip);
      pinned = true;
    };
    return trigger;
  }

  function button(type, info = false) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = info ? "type-info" : "type-label";
    const name = L.types[type][0];
    b.setAttribute("aria-label", "About the " + name + " player type");
    if (!info) b.textContent = name;
    return attach(b, type, true);
  }

  document.addEventListener("pointerdown", event => {
    if (!active?.trigger.contains(event.target) && !active?.tip.contains(event.target)) close();
  }, true);
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && active) {
      event.preventDefault();
      event.stopPropagation();
      close();
    }
  }, true);
  document.addEventListener("scroll", close, true);
  window.addEventListener("resize", close);
  return { attach, button, close };
})();
