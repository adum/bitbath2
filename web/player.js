"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const query = new URLSearchParams(location.search);
  const requested = query.get("id");
  const map = query.get("map") === "micro" ? "micro" : "islets";
  const league = BitbathLeagues.pageLeague(query);
  const ladder = league === "minute" ? "minute" : map;
  const context = new URLSearchParams({ map, league }).toString();
  for (const a of document.querySelectorAll('nav a[href="/"], nav a[href="play.html"], nav a[href="humans.html"], nav [data-challenges], #new-match'))
    a.search = context;
  const date = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
  let version = 0, keyRequest = 0;
  function el(tag, text) {
    const item = document.createElement(tag);
    item.textContent = text;
    return item;
  }
  function hideKey() {
    keyRequest++;
    $("player-key").value = "";
    $("player-key").hidden = $("copy").hidden = true;
    $("copy").textContent = "Copy key";
    $("reveal").textContent = "Reveal API key";
    $("reveal").disabled = false;
    $("reveal").setAttribute("aria-expanded", "false");
  }
  const gamesLabel = (n, adjective) => n.toLocaleString() + " " + adjective + " game" + (n === 1 ? "" : "s");
  async function read(id, session, query = "") {
    const r = await fetch("/api/players/" + encodeURIComponent(id) + query, {
      headers: session ? { Authorization: "Bearer " + session.token } : {}, cache: "no-store",
    });
    if (!r.ok) throw new Error(r.status === 404 ? "Player not found." : "Could not load this profile. Try again.");
    return r.json();
  }
  function gameRow(game, own) {
    const row = document.createElement("tr");
    const cell = value => row.insertCell().append(value);
    cell(game.opponent);
    cell(game.map === "Islets" ? "Islets · " + (game.league === "minute" ? "1 Minute" : "Fast") : game.map);
    const mode = game.rated ? "Rated" : "Unrated";
    row.lastElementChild.append(el("small", game.delta == null ? mode : mode + " · " + (game.delta > 0 ? "+" : "") + game.delta + " Elo"));
    cell(String(Math.max(1, game.round)));
    cell(date.format(game.updatedAt));
    const resume = own && !game.outcome;
    // A match, or a game against a bot the arena's PC hosts, shows no board to others until it ends.
    if ((game.multiplayer || game.hosted) && !game.outcome) {
      if (own) {
        const open = el("a",game.yourTurn ? "Play your turn" : "View game");
        open.href = "play.html?match=" + encodeURIComponent(game.id);
        cell(open);
        if (!game.yourTurn) row.lastElementChild.append(el("small","Opponent’s turn"));
      } else cell("In progress");
      return row;
    }
    const link = el("a", resume ? "Resume" : game.outcome ? ({win:"Win", loss:"Loss", draw:"Draw"})[game.outcome] + " · Replay" : "View board");
    const context = { map: game.map.toLowerCase(), league: game.league };
    link.href = "play.html?" + new URLSearchParams(resume ? { ...context, resume: game.id } :
      { ...context, position: "latest", replay: "/api/games/" + game.id + "/replay" });
    if (resume) link.className = "resume";
    cell(link);
    if (own && game.multiplayer && game.outcome) {
      const rematch = el("a","Rematch");
      rematch.href="challenges.html?"+new URLSearchParams({player:game.opponentId,map:game.map.toLowerCase(),league:game.league,mode:game.rated?"rated":"unrated"});
      const next=el("small",""); next.append(rematch); row.lastElementChild.append(next);
    }
    return row;
  }
  function history(group, page, id, session, seq) {
    const container = $(group);
    container.replaceChildren();
    if (!page.games.length) {
      const empty = el("p", group === "active" ? "No games in progress." : "No finished games yet.");
      empty.className = "muted"; container.append(empty); return;
    }
    const wrap = document.createElement("div"), table = document.createElement("table");
    wrap.className = "table-scroll"; table.className = "human-table";
    table.setAttribute("aria-labelledby", group + "-title");
    const headings = table.createTHead().insertRow();
    for (const label of ["Opponent", "Map", "Round", "Last played", group === "active" ? "Game" : "Result"]) headings.append(el("th", label));
    const body = table.createTBody(), more = el("button", "Show more"), shown = new Set();
    more.className = "more"; more.type = "button";
    const add = part => {
      for (const game of part.games) {
        if (shown.has(game.id)) continue;
        shown.add(game.id);
        body.append(gameRow(game, session?.user.id === id));
      }
      more.hidden = part.next == null; page = part;
    };
    add(page); wrap.append(table); container.append(wrap, more);
    more.onclick = async () => {
      more.disabled = true;
      try {
        const data = await read(id, session, "?" + group + "=" + page.next);
        if (version === seq) { add(data[group]); more.textContent = "Show more"; }
      } catch { more.textContent = "Try loading more"; }
      finally { more.disabled = false; }
    };
  }
  async function load() {
    const seq = ++version;
    hideKey();
    $("challenge-player").hidden = true;
    $("email").textContent = $("account-status").textContent = "";
    $("account-settings").hidden = $("details").hidden = $("new-match").hidden = true;
    const session = PlayerAccount.session, id = requested || session?.user.id;
    if (!id) { $("name").textContent = "Player profile"; $("status").textContent = "Log in to see your profile."; return; }
    try {
      const data = await read(id, session);
      if (seq !== version) return;
      document.title = data.player.name + " | Bitbath";
      $("name").textContent = data.player.name;
      $("profile-description").textContent = data.player.description || "";
      $("profile-description").hidden = !data.player.description;
      $("status").textContent = "";
      const r = data.record;
      const record = BitbathLeagues.recordFormat([r]);
      $("record-label").textContent = record.label;
      $("record").textContent = record.format(r);
      $("record-games").textContent = gamesLabel(r.finished, "finished");
      for (const [map, rating] of Object.entries(data.ratings)) {
        $(map).textContent = rating.games ? rating.elo.toLocaleString() + (rating.provisional ? "?" : "") : "—";
        const info = $(map + "-games");
        info.textContent = (rating.games && rating.provisional ? "Provisional · " : "") + gamesLabel(rating.games, "rated");
        if (rating.games && rating.interval) info.append(document.createElement("br"),
          "90% range " + rating.interval.map(n => n.toLocaleString()).join("–"));
      }
      for (const group of ["active", "finished"]) history(group, data[group], id, session, seq);
      $("details").hidden = false;
      RatingHistory.show(data.ratingHistory, ladder);
      if (!PlayerAccount.local && session?.user.id !== id) {
        $("challenge-player").href="challenges.html?"+new URLSearchParams({player:id,map,league});
        $("challenge-player").hidden=false;
      }
      if (session?.user.id === id) {
        $("edit-settings").hidden = !session.token;
        $("new-match").hidden = $("account-settings").hidden = false;
        $("email").textContent = session.user.email || "";
      }
    } catch (error) { if (seq === version) $("status").textContent = error.message; }
  }
  $("reveal").onclick = async () => {
    if (!$("player-key").hidden) { hideKey(); return; }
    const session = PlayerAccount.session, seq = ++keyRequest;
    if (!session) return;
    $("reveal").disabled = true;
    try {
      const r = await fetch("/api/account/key", { headers: { Authorization: "Bearer " + session.token }, cache: "no-store" });
      if (r.status === 401) PlayerAccount.invalidate(session.token);
      if (!r.ok) throw new Error();
      const data = await r.json();
      if (seq !== keyRequest || PlayerAccount.session !== session) return;
      $("player-key").value = data.key;
      $("player-key").hidden = $("copy").hidden = false;
      $("reveal").textContent = "Hide API key";
      $("reveal").setAttribute("aria-expanded", "true");
    } catch { if (seq === keyRequest) $("account-status").textContent = "Could not load your key. Try again."; }
    finally { if (seq === keyRequest) $("reveal").disabled = false; }
  };
  $("copy").onclick = async () => {
    try { await navigator.clipboard.writeText($("player-key").value); $("copy").textContent = "Copied"; }
    catch { $("player-key").select(); $("account-status").textContent = "Key selected. Use your copy shortcut."; }
  };
  $("logout").onclick = async () => {
    const session = PlayerAccount.session;
    if (!session) return;
    $("logout").disabled = true; hideKey();
    try {
      const r = await fetch("/api/account/logout", { method: "POST", headers: { Authorization: "Bearer " + session.token } });
      if (!r.ok) throw new Error();
      PlayerAccount.invalidate(session.token);
    } catch { $("account-status").textContent = "Could not log out. Try again."; }
    finally { $("logout").disabled = false; }
  };
  window.addEventListener("pagehide", hideKey);
  window.addEventListener("pageshow", e => { if (e.persisted) PlayerAccount.refresh().then(load); });
  PlayerAccount.ready.then(() => { window.addEventListener("bitbath-account", load); load(); });
})();
