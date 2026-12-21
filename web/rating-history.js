"use strict";
// Both profile pages use settled estimates. An account settles once per
// rated game, while a runner can publish a single estimate for a whole batch.
const RatingHistory = (() => {
  const names = { islets: "Fast", minute: "1 Minute", micro: "Micro" };
  const number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });
  const period = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric" });
  const date = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
  const hasRange = p => Number.isFinite(p.low) && Number.isFinite(p.high);
  let observer;

  function el(tag, css, text) {
    const node = document.createElement(tag);
    if (css) node.className = css;
    if (text) node.textContent = text;
    return node;
  }
  function svg(tag, attrs, text) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (text) node.textContent = text;
    return node;
  }

  function step(size) {
    const scale = 10 ** Math.floor(Math.log10(size));
    return [1, 2, 2.5, 5, 10].find(n => n * scale >= size) * scale;
  }

  function plot(chart, tip, dates, points, unit, level) {
    const width = chart.clientWidth, height = chart.clientHeight;
    if (!width || !height) return;
    const last = points.length - 1;
    let min = Infinity, max = -Infinity, start = Infinity, end = -Infinity;
    for (const p of points) {
      min = Math.min(min, p.elo, p.low ?? p.elo);
      max = Math.max(max, p.elo, p.high ?? p.elo);
      start = Math.min(start, p.at);
      end = Math.max(end, p.at);
    }
    const tick = step(Math.max(1, (max - min) / (height > 240 ? 6.5 : 5)));
    const floor = Math.floor(min / tick) * tick, ceiling = Math.ceil(max / tick) * tick;
    const left = 50, right = width - 9, top = 14, bottom = height - 32;
    const y = v => top + (ceiling - v) / (ceiling - floor) * (bottom - top);
    // Concurrent games can settle out of timestamp order. Use the sequence
    // for these and for short sessions, where dates would all look alike.
    const span = end - start;
    const timeline = span >= 2 * 86400000 && points.every((p, i) => !i || p.at > points[i - 1].at);
    dates.hidden = timeline;
    dates.textContent = period.formatRange(start, end);
    const xs = points.map((p, i) => left + (right - left) * (timeline ? (p.at - start) / span : i / last));
    const labels = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric",
      year: new Date(start).getFullYear() === new Date(end).getFullYear() ? undefined : "numeric" });
    chart.replaceChildren();
    for (let v = floor; v <= ceiling; v += tick) {
      chart.append(svg("line", { x1: left, x2: right, y1: y(v), y2: y(v), class: "history-grid" }),
        svg("text", { x: left - 10, y: y(v) + 4, "text-anchor": "end" }, number.format(v)));
    }
    const count = Math.max(1, Math.floor((right - left) / (timeline ? 130 : 100)));
    const stride = Math.ceil(step(last / count));
    function label(x, text, anchor) {
      chart.append(svg("text", { x, y: bottom + 24, "text-anchor": anchor }, text));
    }
    label(left, timeline ? labels.format(start) : unit + " 1", "start");
    if (timeline) {
      const n = Math.min(count, Math.floor(span / 86400000));
      for (let i = 1; i < n; i++) label(left + (right - left) * i / n, labels.format(start + span * i / n), "middle");
    } else {
      for (let i = stride - 1; i < last; i += stride) {
        if (xs[i] - left > 85 && right - xs[i] > 55) label(xs[i], number.format(i + 1), "middle");
      }
    }
    label(right, timeline ? labels.format(end) : number.format(last + 1), "end");

    // Break the band wherever the runner omitted uncertainty. Never fill
    // across an unknown interval or carry forward a previous estimate.
    const xy = (i, v) => xs[i].toFixed(2) + "," + y(v).toFixed(2);
    for (let i = 0; i <= last; i++) {
      if (!hasRange(points[i])) continue;
      const first = i;
      let d = "M" + xy(i, points[i].high);
      while (i < last && hasRange(points[i + 1])) {
        i++;
        d += "L" + xy(i, points[i].high);
      }
      for (let j = i; j >= first; j--) d += "L" + xy(j, points[j].low);
      chart.append(svg("path", { d: d + "Z", class: first === i ? "history-whisker" : "history-band" }));
    }
    const cursor = svg("line", { y1: top, y2: bottom, class: "history-cursor" });
    const dot = svg("circle", { r: 5, class: "history-dot" });
    chart.append(svg("path", { d: "M" + points.map((p, i) => xy(i, p.elo)).join("L"), class: "history-line" }));
    if (points.length <= 16 && xs.every((x, i) => !i || x - xs[i - 1] > 12)) {
      for (const [i, p] of points.entries()) chart.append(svg("circle", { cx: xs[i], cy: y(p.elo), r: 3, class: "history-point" }));
    }
    chart.append(cursor, dot);

    let selected;
    function select(i, inspect = true) {
      const p = points[i], x = xs[i];
      selected = i;
      cursor.setAttribute("x1", x);
      cursor.setAttribute("x2", x);
      cursor.style.display = inspect ? "" : "none";
      dot.setAttribute("cx", x);
      dot.setAttribute("cy", y(p.elo));
      const when = unit + " " + number.format(i + 1) + " · " + date.format(p.at);
      const elo = number.format(p.elo) + " Elo";
      const range = hasRange(p) ? level + "% range " + number.format(p.low) + "–" + number.format(p.high) : "No interval reported";
      chart.setAttribute("aria-valuenow", i + 1);
      chart.setAttribute("aria-valuetext", [when, elo, range].join(", "));
      tip.hidden = !inspect;
      if (!inspect) return;
      tip.replaceChildren(el("span", "", when), el("strong", "", elo), el("span", "", range));
      const w = tip.offsetWidth, h = tip.offsetHeight, cy = y(p.elo);
      // On a phone there may be no room beside the point. Keep it visible
      // by putting the details above or below it instead.
      const beside = Math.max(x, width - x) >= w + 14;
      const tx = !beside ? x - w / 2 : x > width / 2 ? x - w - 14 : x + 14;
      const ty = beside ? cy - h / 2 : cy > height / 2 ? cy - h - 12 : cy + 12;
      tip.style.left = Math.max(0, Math.min(width - w, tx)) + "px";
      tip.style.top = Math.max(0, Math.min(height - h, ty)) + "px";
    }
    chart.onpointermove = chart.onpointerdown = event => {
      const x = event.clientX - chart.getBoundingClientRect().left;
      let lo = 0, hi = last;
      while (lo < hi) {
        const mid = Math.floor((lo + hi) / 2);
        if (x > (xs[mid] + xs[mid + 1]) / 2) lo = mid + 1;
        else hi = mid;
      }
      if (lo !== selected || tip.hidden) select(lo);
    };
    chart.onpointerleave = event => { if (event.pointerType === "mouse") select(last, false); };
    chart.onfocus = () => select(selected);
    chart.onblur = () => select(last, false);
    chart.onkeydown = event => {
      const next = { ArrowLeft: selected - 1, ArrowDown: selected - 1, ArrowRight: selected + 1,
        ArrowUp: selected + 1, Home: 0, End: last, Escape: last }[event.key];
      if (next == null) return;
      event.preventDefault();
      select(Math.max(0, Math.min(next, last)), event.key !== "Escape");
    };
    select(last, false);
  }

  function show(history, preferred, { bot = false, upload = false } = {}) {
    const section = document.getElementById("rating-history");
    observer?.disconnect();
    section.hidden = true;
    section.replaceChildren();
    const keys = Object.keys(names).filter(key => history?.[key]?.some(p => p.elo !== history[key][0].elo));
    if (!keys.length) return;
    let key = keys.includes(preferred) ? preferred : keys[0];
    const header = el("div", "history-head"), title = el("h2", "", "Rating history");
    title.id = "rating-history-title";
    header.append(title);
    const controls = el("div", "filters");
    if (keys.length > 1) {
      controls.setAttribute("role", "group");
      controls.setAttribute("aria-label", "Rating history league");
      for (const k of keys) {
        const button = el("button", "", names[k]);
        button.type = "button";
        button.onclick = () => { key = k; draw(); };
        controls.append(button);
      }
      header.append(controls);
    } else if (!bot) header.append(el("span", "history-name", names[key]));
    const dates = el("span", "history-name");
    header.append(dates);
    const level = upload ? 95 : 90;
    const legend = el("div", "history-legend");
    const band = el("span", "history-range", upload ? "95% confidence interval" : "90% credible interval");
    legend.append(el("span", "history-elo", "Elo"), band);
    header.append(legend);
    const wrap = el("div", "history-plot"), tip = el("div", "history-tip");
    tip.setAttribute("aria-hidden", "true");
    const chart = svg("svg", { role: "slider", tabindex: 0, "aria-valuemin": 1 });
    wrap.append(chart, tip);
    section.append(header, wrap);
    section.hidden = false;
    function draw() {
      const points = history[key];
      for (const [i, button] of [...controls.children].entries()) button.setAttribute("aria-pressed", keys[i] === key);
      band.hidden = !points.some(hasRange);
      chart.setAttribute("aria-label", names[key] + " Elo history");
      chart.setAttribute("aria-valuemax", points.length);
      plot(chart, tip, dates, points, bot ? "Update" : "Game", level);
    }
    observer = new ResizeObserver(draw);
    observer.observe(chart);
  }
  return { show };
})();
