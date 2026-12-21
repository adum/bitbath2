/* global BitbathLeagues */
"use strict";

// Keep one description per type, shared by filters, table rows and profiles.
// Putting it outside the tables keeps it visible in scrolling opponent lists.
const TypeTips = (() => {
  const L = BitbathLeagues;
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
    const kind = document.createElement("span");
    kind.textContent = type === "reasoning-eval" ? "Benchmark · Fixed after calibration" :
      L.fixed(type) ? "Benchmark · Fixed rating" : "Competitor · Dynamic rating";
    tip.append(title, kind, document.createTextNode(explanation));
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
    tip.hidden = false;
    const { clientWidth: vw, clientHeight: vh } = document.documentElement;
    const option = trigger.closest(".filter-option");
    const box = (option || trigger).getBoundingClientRect();
    const { offsetWidth: width, offsetHeight: height } = tip;
    const edge = 10, gap = 9;
    const clamp = (value, size, margin) => Math.max(margin, Math.min(value, size - margin));
    const above = box.top - gap - height >= edge;
    const below = box.bottom + gap + height <= vh - edge;
    // On desktop keep the other filters clear so people can scan down the list.
    // In a short window, also use the sides when a vertical tip won't fit.
    const right = box.right + gap + width <= vw - edge;
    const leftSpace = box.left - gap - width >= edge;
    let top, left, point;
    if ((option && vw > 800 && right) || (!above && !below && (right || leftSpace))) {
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
