/* global BitbathLeagues, TypeTips, RankedMaps, BitbathBots, ISLETS_STANDINGS, ISLETS_HAND_STANDINGS, ISLETS_AGENT_STANDINGS */
"use strict";

(() => {
  if (new URLSearchParams(location.search).has("replay") || location.hash === "#arena") {
    location.replace("play.html" + location.search);
    return;
  }
  const legacy = () => {
    if (location.hash === "#humans") location.replace("humans.html" + location.search);
  };
  legacy();
  window.addEventListener("hashchange", legacy);
  const $ = id => document.getElementById(id);
  const L = BitbathLeagues;
  const map = new URLSearchParams(location.search).get("map") === "micro" ? "micro" : "islets";
  const micro = map === "micro", title = RankedMaps.names[map];
  const panel = $("league-panel"), filters = $("player-filters");
  const number = new Intl.NumberFormat("en-US");
  const percent = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 1 });
  const startDate = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric" });
  const startTime = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
  const local = location.protocol === "file:";
  const groupNames = { competitors: "Competitors", benchmarks: "Benchmarks" };
  const icon = BitbathBots.icon;
  const pageSize = 20;
  let state, players, feed, request, standingsError, gamesError, ready;
  const el = (tag, text, css) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (css) node.className = css;
    return node;
  };
  function link(name, href, css) {
    const a = el("a", name, css);
    a.href = href;
    return a;
  }
  function control(label, action, css) {
    const button = el("button", label, css);
    button.type = "button";
    button.onclick = action;
    return button;
  }
  function read() {
    const params = new URLSearchParams(location.search);
    const old = { account: "human", guest: "code", entry: "coding-eval", hand: "reasoning-eval" };
    const key = params.get("filter") || params.get("types");
    const page = params.get("view");
    const offset = Number(params.get("offset"));
    return {
      league: L.pageLeague(params),
      page: ["games", "rules"].includes(page) ? page : "rankings",
      filter: L.validFilter(key) ? key : Object.hasOwn(old, key) ? old[key] : "all",
      offset: page === "games" && Number.isSafeInteger(offset) && offset > 0 ? offset : 0,
    };
  }
  function choose(changes) {
    const next = { ...state, offset: 0, ...changes };
    const url = new URL(location.href);
    url.searchParams.delete("types");
    for (const [key, value] of Object.entries({ league: micro ? null : next.league,
      view: next.page === "rankings" ? null : next.page, filter: next.filter === "all" ? null : next.filter, offset: next.offset })) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    history.pushState(null, "", url);
    open();
  }
  $("standings-title").textContent = title;
  $("leagues").hidden = micro;
  if (micro) {
    $("league-terrain").src = "micro-map.svg";
    $("other-map").textContent = "Islets leaderboard";
    $("other-map").href = "?map=islets";
  }
  const leagueButtons = document.querySelectorAll("[data-league]");
  for (const b of leagueButtons) b.onclick = () => choose({ league: b.dataset.league });
  const pages = document.querySelectorAll("[data-page]");
  for (const b of pages) b.onclick = () => choose({ page: b.dataset.page });
  function clock() {
    if (micro) return "Capture the opponent’s last city on a 12 × 8 map in 80 rounds.";
    return (state.league === "minute" ? "60 seconds per turn, with no time bank." : "1 second per turn, plus banked time.") +
      " Humans are always untimed.";
  }
  function filterButton(key, name, group) {
    const b = control("", () => choose({ filter: state.filter === key ? "all" : key }), group ? "filter-heading" : "");
    b.append(el("span", name, "filter-label"));
    b.dataset.filter = key;
    b.setAttribute("aria-label", name);
    if (!group) {
      b.prepend(icon(key));
      b.append(el("span", "", "filter-size"));
    }
    return b;
  }
  const all = filterButton("all", "All players");
  filters.append(all);
  for (const [group, types] of Object.entries(L.groups)) {
    const section = el("div", null, "type-group");
    section.setAttribute("role", "group");
    section.setAttribute("aria-label", groupNames[group]);
    section.append(filterButton(group, groupNames[group], true));
    for (const key of types) {
      const option = el("div", null, "filter-option");
      const filter = filterButton(key, L.types[key][0]);
      option.append(TypeTips.attach(filter, key), TypeTips.button(key, true));
      section.append(option);
    }
    filters.append(section);
  }
  function table(headings) {
    const table = el("table", null, "league-table");
    const head = table.createTHead().insertRow();
    for (const [title, css] of headings) {
      const th = el("th", title, css);
      th.scope = "col";
      head.append(th);
    }
    panel.append(table);
    return table.createTBody();
  }
  function cell(tr, content, css) {
    const td = tr.insertCell();
    if (css) td.className = css;
    td.append(content);
    return td;
  }
  const playerLink = p => p.id ? link(p.name, L.link(p, map, state.league), "league-name") : el("span", p.name);
  function smallType(type, css) {
    const label = el("small", null, css);
    label.append(TypeTips.button(type));
    return label;
  }
  function rankings() {
    const rows = players.filter(p => L.matches(p.type, state.filter));
    if (!rows.length) {
      if (ready || local || standingsError) {
        const label = groupNames[state.filter] || L.types[state.filter]?.[0] || "player";
        const message = "No " + label + " results yet in " + (micro ? "Micro" : L.names[state.league]) + ".";
        panel.append(el("p", message, "empty-league"));
        if (state.filter === "human") panel.append(link("Play " + title, $("start-league").href, "league-action"));
      }
      return;
    }
    const timed = players.some(p => p.seconds != null);
    const record = L.recordFormat(rows);
    const body = table([["Rank", "position"], ["Player", "entry"], ["Type", "category"], ["Elo"],
      ["Games", "played"], [record.label, "record"], [timed ? "Avg. turn" : "Win rate", "metric"], ["", "more"]]);
    body.parentElement.setAttribute("aria-label", title + " " + L.names[state.league] + " overall rankings");
    for (const p of rows) {
      const row = body.insertRow();
      cell(row, String(p.rank), "position");
      const main = el("div", null, "player-identity");
      const info = el("div");
      info.append(playerLink(p), smallType(p.type, "inline-type"));
      if (p.owner) info.append(link("by " + p.owner, L.link({ account: true, id: p.ownerId }, map, state.league), "league-owner"));
      const mark = p.account || !/^(gpt|claude|gemini)-/.test(p.id) ? icon(p.type) : BitbathBots.badge(p.id);
      main.append(mark, info);
      cell(row, main, "entry");
      cell(row, TypeTips.button(p.type), "category");
      const rating = cell(row, number.format(Math.round(p.rating)) + (p.provisional ? "?" : ""), "league-elo");
      if (L.locked(p)) {
        rating.prepend(icon("lock"));
        rating.setAttribute("aria-label", "Fixed rating " + rating.textContent);
      } else if (p.provisional) {
        rating.setAttribute("aria-label", "Provisional rating " + number.format(Math.round(p.rating)));
      }
      if (p.interval) rating.title = (p.account || p.deviation != null ? "90%" : "95%") + " range " + p.interval.map(Math.round).join("–");
      cell(row, number.format(p.games), "played");
      cell(row, p.games ? record.format(p) : "—", "record");
      const avg = p.type === "human" ? "Untimed" : p.seconds == null ? "—" : p.seconds.toFixed(p.seconds < 1 ? 2 : 1) + "s";
      cell(row, timed ? avg : p.games ? percent.format(p.wins / p.games) : "—", "metric");
      const more = link("", L.link(p, map, state.league));
      more.setAttribute("aria-label", "Open " + p.name + "’s profile");
      more.append(icon("arrow"));
      cell(row, more, "more");
      row.onclick = event => {
        if (!event.target.closest("a,button") && !window.getSelection()?.toString()) more.click();
      };
    }
    if (feed?.games.length) {
      const heading = el("div", null, "recent-heading");
      heading.append(el("h2", state.filter === "all" ? "Latest game" : "Recent games"),
        control("Browse games →", () => choose({ page: "games" })));
      panel.append(heading);
      gameTable(feed.games);
    }
    panel.append(el("p", "A question mark indicates a provisional rating. " +
      "Eval ratings keep updating after the mark disappears at a deviation of 75 Elo or less. " +
      (state.league === "minute" ? "Reference ratings start from Fast calibration. Only 1 Minute games count here." :
        "Accounts appear after their first rated game."), "league-note"));
  }
  function gamePlayer(p, linked) {
    const player = linked ? playerLink(p) : el("span", p.name);
    const score = p.rating == null ? "Unrated" : number.format(Math.round(p.rating));
    const rating = el("span", "(" + score + ")", "game-elo");
    rating.title = p.rating == null ? "No league rating yet" : "Current " + (micro ? "Micro" : L.names[state.league]) + " Elo";
    player.append(" ", rating);
    return player;
  }
  function gameStart(ms) {
    if (ms == null) return "—";
    const start = new Date(ms);
    if (!Number.isFinite(start.getTime())) return "—";
    const time = el("time", startDate.format(start));
    time.dateTime = start.toISOString();
    time.title = start.toLocaleString(undefined, { timeZoneName: "short" });
    time.append(" ", el("span", startTime.format(start)));
    return time;
  }
  function gameTable(games) {
    const body = table([["Player 1", "seat"], ["Player 2", "seat"], ["Seed", "seed"], ["Rounds", "rounds"],
      ["Winner", "winner"], ["Started", "started"], ["", "watch"]]);
    body.parentElement.classList.add("league-games");
    for (const game of games) {
      const row = body.insertRow();
      for (const p of game.seats) {
        const seat = cell(row, gamePlayer(p, true), "seat");
        seat.append(smallType(p.type));
      }
      cell(row, String(game.seed ?? "—"), "seed");
      cell(row, String(game.round), "rounds");
      cell(row, game.winner ? gamePlayer(game.seats[game.winner - 1], false) : "Draw", "winner");
      cell(row, gameStart(game.startedAt), "started");
      const watch = link("Replay", "play.html?" + new URLSearchParams({ map, league: state.league, replay: game.replay }), "league-action");
      watch.setAttribute("aria-label", "Replay " + game.seats.map(p => p.name).join(" vs ") + ", seed " + game.seed);
      watch.prepend(icon("play"));
      cell(row, watch, "watch");
    }
  }
  function games() {
    if (!feed) return;
    if (feed.games.length) gameTable(feed.games);
    else panel.append(el("p", state.filter === "all" ? "No finished games in this league yet." : "No finished games match this filter.", "empty-league"));
    if (!feed.total && !state.offset) return;
    const paging = el("div", null, "league-paging");
    const go = offset => {
      choose({ offset });
      $("league-pages").scrollIntoView({ block: "start" });
    };
    const prev = control("Previous", () => go(Math.max(0, state.offset - pageSize)));
    const next = control("Next", () => go(state.offset + pageSize));
    prev.disabled = !state.offset;
    next.disabled = state.offset + pageSize >= feed.total;
    const where = feed.games.length ? (state.offset + 1) + "–" + (state.offset + feed.games.length) + " of " + number.format(feed.total) : "";
    paging.append(el("span", where), prev, next);
    panel.append(paging);
  }
  function rules() {
    const rules = el("div", null, "league-rules");
    for (const [label, detail] of [
      ["Map", micro ? "Micro has two neutral cities and an 80-round limit." :
        "Capture your port, ferry wheat from the middle island and take the opponent’s last city. Islets has 24 × 18 hexes and a 300-round limit."],
      ["Turn clock", micro ? "Human players have no time limit." : clock() +
        (state.league === "minute" ? " Thinking, code and orders share the same minute." : "")],
      ["Rankings", "Each league has one continuous Elo ranking. Filtering keeps each player’s overall rank. Only finished rated games affect Elo."],
    ]) {
      const row = el("div");
      row.append(el("strong", label), el("p", detail));
      rules.append(row);
    }
    const split = el("div", null, "league-groups");
    for (const [group, types] of Object.entries(L.groups)) {
      const column = el("section");
      const head = el("h2", groupNames[group]);
      head.append(el("small", group === "competitors" ? "Dynamic ratings" : "Only reference bots have fixed ratings"));
      column.append(head);
      for (const type of types) {
        const item = el("div"), info = el("div");
        info.append(el("strong", L.types[type][0]), el("p", L.types[type][1]));
        item.append(icon(type), info);
        column.append(item);
      }
      split.append(column);
    }
    panel.append(rules, split);
    if (micro) return;
    const models = BitbathBots.modelPlayers(ISLETS_STANDINGS, ISLETS_HAND_STANDINGS, ISLETS_AGENT_STANDINGS);
    if (models.length) {
      const archive = el("details", null, "league-archive");
      archive.append(el("summary", "Earlier model trials and replays"),
        el("p", "These trials used different time limits. Their results don’t count toward either league."));
      for (const p of models) {
        const a = link(p.name, BitbathBots.page(p.id, map) + "&archive=1");
        a.append(el("small", (p.kind === "hand" ? "Reasoning Eval" : "Agent") + " · " + p.limits.seconds / 60 + " min per turn"));
        archive.append(a);
      }
      panel.append(archive);
    }
  }
  function render() {
    const gamePage = state.page === "games";
    filters.hidden = state.page === "rules";
    $("league-content").classList.toggle("with-filters", !filters.hidden);
    const label = gamePage ? "All games" : "All players";
    all.querySelector(".filter-label").textContent = label;
    all.setAttribute("aria-label", label);
    for (const b of filters.querySelectorAll("[data-filter]")) {
      b.setAttribute("aria-pressed", String(b.dataset.filter === state.filter));
      const count = b.querySelector(".filter-size");
      if (count) count.textContent = gamePage ? "" : number.format(players.filter(p => L.matches(p.type, b.dataset.filter)).length);
    }
    const key = $("league-key");
    key.replaceChildren();
    if (gamePage && feed) key.textContent = number.format(feed.total) + (feed.total === 1 ? " game" : " games");
    else if (state.page === "rankings" && state.filter === "code" && !micro)
      key.append(link("Upload a bot", "mybots.html?league=" + state.league + "#upload-heading", "league-action"));
    else if (state.page === "rankings" && players.some(p => L.locked(p) && L.matches(p.type, state.filter)))
      key.append(icon("lock"), "Fixed rating");
    TypeTips.close();
    panel.replaceChildren();
    ({ rankings, games, rules })[state.page]();
    $("league-status").textContent = filters.hidden ? "" : gamePage ?
      (local ? "Game history is available on the hosted site." : gamesError ? "Couldn’t load games. Retrying…" : !feed ? "Loading games…" : "") :
      (local ? "Online standings and games are available on the hosted site." :
        standingsError ? "Live standings are unavailable. Retrying…" : !ready ? "Loading live standings…" : "");
  }
  async function refresh() {
    if (local || state.page === "rules" || document.hidden || request) return;
    const current = request = new AbortController();
    const signal = AbortSignal.any([current.signal, AbortSignal.timeout(15000)]);
    const rankings = state.page === "rankings";
    const params = new URLSearchParams({ league: state.league, map, filter: state.filter, offset: state.offset,
      limit: rankings ? state.filter === "all" ? 1 : 3 : pageSize });
    if (rankings) params.set("preview", "1");
    const [list, history] = await Promise.allSettled([
      rankings ? L.load(map, state.league, signal) : null,
      fetch("/api/arena/games?" + params, { cache: "no-store", signal }).then(r => r.ok ? r.json() : Promise.reject()),
    ]);
    if (current !== request) return;
    request = null;
    const before = JSON.stringify([players, feed, ready, standingsError, gamesError]);
    if (rankings) {
      standingsError = list.status !== "fulfilled";
      if (!standingsError) { players = list.value; ready = true; }
    }
    gamesError = history.status !== "fulfilled";
    if (!gamesError) feed = history.value;
    if (before !== JSON.stringify([players, feed, ready, standingsError, gamesError])) render();
  }
  function open() {
    request?.abort();
    request = null;
    const previous = state;
    state = read();
    if (previous?.league !== state.league) {
      players = L.rank(L.field(map, state.league));
      ready = standingsError = false;
    }
    feed = null;
    gamesError = false;
    document.title = title + (micro ? "" : " · " + L.names[state.league]) + " " + state.page + " | Bitbath";
    for (const b of leagueButtons) b.setAttribute("aria-pressed", String(b.dataset.league === state.league));
    for (const b of pages) b.setAttribute("aria-pressed", String(b.dataset.page === state.page));
    $("clock-rule").textContent = clock();
    $("nav-play").href = $("start-league").href = "play.html?" + new URLSearchParams({ map, league: state.league });
    $("start-tutorial").hidden = micro;
    $("start-tutorial").href = "play.html?lesson=move&league=" + state.league;
    document.querySelector('nav a[href^="mybots.html"]').href = "mybots.html?league=" + state.league;
    document.querySelector("nav [data-challenges]").href = "challenges.html?" + new URLSearchParams({ map, league: state.league });
    document.querySelector('nav a[href^="humans.html"]').href = "humans.html?" + new URLSearchParams({ map, league: state.league });
    $("start-league").lastChild.textContent = "Play " + title;
    $("other-map").href = "?map=" + (micro ? "islets" : "micro") + (state.filter !== "all" ? "&filter=" + state.filter : "");
    render();
    refresh();
  }
  open();
  setInterval(refresh, 30000);
  window.addEventListener("popstate", open);
  window.addEventListener("pageshow", refresh);
  document.addEventListener("visibilitychange", refresh);
})();
