/* global ISLETS_STANDINGS, MICRO_STANDINGS */
"use strict";

(() => {
  if (new URLSearchParams(location.search).has("replay") || location.hash === "#arena") {
    location.replace("play.html" + location.search);
    return;
  }
  function openLegacyScoreboard() {
    if (location.hash !== "#humans") return false;
    location.replace("humans.html" + location.search);
    return true;
  }
  if (openLegacyScoreboard()) return;
  window.addEventListener("hashchange", openLegacyScoreboard);
  const $ = (id) => document.getElementById(id);
  const micro = new URLSearchParams(location.search).get("map") === "micro";
  const board = micro ? MICRO_STANDINGS : ISLETS_STANDINGS;
  if (micro) {
    $("standings-title").textContent = "Micro leaderboard";
    document.title = "Bitbath | Micro leaderboard";
    document.querySelector('meta[name="description"]').content = "Current Micro Elo rankings for human players, API bots and tournament bots.";
    $("overview-text").textContent = "Capture the opponent's last city on the smallest ranked map.";
    $("map-size").textContent = "12 × 8 hexes";
    $("map-limit").textContent = "80-round limit";
    const image = document.querySelector(".terrain");
    image.src = "micro-map.svg";
    image.alt = "Micro map for seed 1001";
    image.classList.add("micro");
    $("play-label").textContent = "Play Micro";
    document.querySelector(".play-map").href = "play.html?map=micro";
    $("other-map").textContent = "Islets leaderboard";
    $("other-map").href = "?map=islets";
  }
  const number = new Intl.NumberFormat("en-US");
  const pct = new Intl.NumberFormat("en-US", {style: "percent", maximumFractionDigits: 1});
  const titleCase = (text) => text.charAt(0).toUpperCase() + text.slice(1);

  function botName(id) {
    return id.replace(/^gpt-/i, "GPT‑").replace(/(\d)-(\d)(?=-|$)/g, "$1.$2")
      .split("-").map(titleCase).join(" ").replace(/^Deepseek\b/, "DeepSeek");
  }

  function badge(id) {
    const vendor = id.split("-")[0];
    const mark = document.createElement("span");
    mark.className = "bot-mark mark-" + vendor;
    mark.setAttribute("aria-hidden", "true");
    const paths = {
      gpt: '<g fill="none" stroke="currentColor" stroke-width="1.7"><path d="m12 2 7 4v8l-7 4-7-4V6Z"/><path d="m8.5 8 7-4 6 3.5v7L17 17m-4 5-7-4v-8l7-4 4 2.5v5l-5 3-4-2.5V9"/></g>',
      gemini: '<path fill="currentColor" d="M12 1.5C13 8 16 11 22.5 12c-6.5 1-9.5 4-10.5 10.5C11 16 8 13 1.5 12 8 11 11 8 12 1.5Z"/>',
      claude: '<g stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="m12 2 .3 20M2 12l20-.6M5 5l14 14M19.4 5 5 19M8.5 3l7 18M3 8.5l18 7M15.6 3 8.5 21m12-13-17 8"/></g>',
    };
    mark.innerHTML = '<svg viewBox="0 0 24 24">' + (paths[vendor] || '<g fill="none" stroke="currentColor" stroke-width="1.6"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9Z"/><path d="m8 10 4 2.5 4-2.5m-4 2.5v4"/></g>') + "</svg>";
    return mark;
  }

  const bots = board.rows.map(bot => ({
    ...bot, id: bot.bot, name: botName(bot.bot), games: bot.wins + bot.draws + bot.losses,
  }));
  const categories = {
    account: ["Accounts", "Account"],
    entry: ["LLM bots", "LLM"],
    reference: ["Reference bots", "Reference"],
    guest: ["Guest bots", "Guest"],
  };
  const filters = new Map();
  const query = new URLSearchParams(location.search);
  const initialTypes = query.has("types") ? query.get("types").split(",") : null;
  // Accounts, and on Islets the bots players upload, come from the site, so
  // their filters are there before the rows arrive.
  const fetched = kind => kind === "account" || (kind === "guest" && !micro);
  for (const [kind, [label]] of Object.entries(categories)) {
    if (!fetched(kind) && !bots.some(bot => bot.kind === kind)) continue;
    const control = document.createElement("input");
    control.type = "checkbox";
    control.value = kind;
    control.checked = !initialTypes || initialTypes.includes(kind);
    const caption = document.createElement("label");
    const count = document.createElement("span");
    count.className = "filter-count";
    caption.append(control, label, count);
    $("entry-filters").append(caption);
    filters.set(kind, { control, count });
    control.onchange = () => { syncMapLink(); showStandings(); };
  }
  function syncMapLink() {
    const url = new URL($("other-map").href);
    const selected = [...filters].filter(([, f]) => f.control.checked).map(([kind]) => kind);
    if (selected.length === filters.size) url.searchParams.delete("types");
    else url.searchParams.set("types", selected.join(","));
    $("other-map").href = url.href;
  }

  let accounts = null;
  let uploads = [];
  let loadError = false;
  const localFile = location.protocol === "file:";
  function showStandings() {
    const entries = bots.concat(accounts || [], uploads);
    for (const [kind, { count }] of filters) {
      count.textContent = kind === "account" && accounts === null ? "" :
        "(" + number.format(entries.filter(row => row.kind === kind).length) + ")";
    }
    const rows = entries.filter(row => filters.get(row.kind)?.control.checked)
      .sort((a, b) => Math.round(b.rating) - Math.round(a.rating) || a.name.localeCompare(b.name) ||
        a.kind.localeCompare(b.kind) || a.id.localeCompare(b.id));
    const result = document.createDocumentFragment();
    let rank = 0, previousElo;
    for (const [i, entry] of rows.entries()) {
      const tr = document.createElement("tr");
      function cell(value, css) {
        const td = tr.insertCell();
        if (css) td.className = css;
        td.textContent = value;
        return td;
      }
      const rating = Math.round(entry.rating);
      if (rating !== previousElo) rank = i + 1;
      previousElo = rating;
      cell(String(rank).padStart(2, "0"), "place");
      const type = cell("", "bot-type");
      const origin = document.createElement("span");
      origin.className = "origin-label type-" + entry.kind;
      origin.textContent = categories[entry.kind][1];
      type.append(origin);
      if (entry.kind === "entry") tr.className = "llm-entry";
      const account = entry.kind === "account";
      const name = document.createElement(account ? "a" : "span");
      name.className = "bot-name";
      if (account) name.href = "player.html?id=" + encodeURIComponent(entry.id);
      else name.append(badge(entry.id));
      name.append(entry.name);
      cell("").append(name);
      if (entry.owner) {
        const owner = document.createElement("a");
        owner.className = "bot-owner";
        owner.href = "player.html?id=" + encodeURIComponent(entry.ownerId);
        owner.textContent = "by " + entry.owner;
        name.append(owner);
        name.title = "Uploaded by " + entry.owner + " on My bots, and rated as a guest in the arena";
      }
      const elo = cell(String(rating), "rating");
      if (entry.interval) elo.title = "95% interval: " + entry.interval.map(Math.round).join("-");
      const share = entry.games ? entry.wins / entry.games : 0;
      const rate = document.createElement("span");
      rate.className = "rate";
      const bar = document.createElement("span");
      bar.className = "rate-bar";
      bar.setAttribute("aria-hidden", "true");
      const fill = document.createElement("i");
      fill.style.width = (100 * share) + "%";
      bar.append(fill);
      rate.append(bar, entry.games ? pct.format(share) : "—");
      rate.title = number.format(entry.wins) + " wins in " + number.format(entry.games) + (account ? " rated games" : " tournament games");
      cell("").append(rate);
      result.append(tr);
    }
    $("standings-rows").replaceChildren(result);
    const accountsSelected = filters.get("account").control.checked;
    let message = "";
    if (accountsSelected && accounts === null && localFile) message = "Account standings are available on the hosted site.";
    else if (accountsSelected && loadError) message = accounts ? "Showing the last account standings. Retrying…" : "Account standings are unavailable. Retrying…";
    else if (accountsSelected && accounts === null) message = "Loading account standings…";
    else if (!rows.length) message = accountsSelected ? "No accounts have finished a rated game on this map yet." : "Select a category to show entries.";
    $("account-standings-status").textContent = message;
    $("account-standings-status").hidden = !message;
  }

  const botScale = board.anchor ? "Tournament Elo is anchored to " + botName(board.anchor.bot) + " at " +
    number.format(board.anchor.rating) + "." : "Tournament Elo is centered at 1,500.";
  $("rating-note").textContent = "Accounts appear after their first rated result on this map. " + botScale +
    (micro ? "" : " Bots that players upload on My bots are rated against the tournament bots as guests, in a table of their own.");
  syncMapLink();
  showStandings();
  let fetching = false, lastSnapshot;
  async function refreshAccounts() {
    if (fetching || document.hidden || localFile) return;
    fetching = true;
    try {
      const res = await fetch("/api/leaderboard/accounts?map=" + (micro ? "micro" : "islets"), {
        cache: "no-store", signal: AbortSignal.timeout(15000),
      });
      if (!res.ok) throw new Error("Account standings unavailable");
      const data = await res.json();
      if (!Array.isArray(data.accounts)) throw new Error("Invalid account standings");
      // Uploaded bots play Islets only. Without them, the accounts still show.
      const guests = micro ? [] : await fetch("/api/uploads/standings", { cache: "no-store", signal: AbortSignal.timeout(15000) })
        .then(r => r.ok ? r.json() : { bots: [] }).then(d => Array.isArray(d.bots) ? d.bots : [], () => []);
      const snapshot = JSON.stringify([data.accounts, guests]);
      if (snapshot !== lastSnapshot || loadError) {
        uploads = guests.map(row => ({ ...row, kind: "guest", id: row.bot, name: row.name + " v" + row.version }));
        accounts = data.accounts.map(row => ({ ...row, kind: "account" }));
        loadError = false;
        lastSnapshot = snapshot;
        showStandings();
      }
    } catch {
      if (!loadError) { loadError = true; showStandings(); }
    } finally { fetching = false; }
  }
  refreshAccounts();
  setInterval(refreshAccounts, 30000);
  window.addEventListener("pageshow", refreshAccounts);
  document.addEventListener("visibilitychange", refreshAccounts);
})();
