"use strict";
// The player's games in progress, which Play opens while there are any: the
// games against people, then the unfinished games against bots, each to
// open, and a new game.
(() => {
  const $ = id => document.getElementById(id);
  const date = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
  const el = (tag, text, css) => { const e = document.createElement(tag); e.textContent = text; if (css) e.className = css; return e; };
  let session, version = 0;
  function row(title, info, open) {
    const entry = el("div", "", "challenge-row"), details = el("div", ""), controls = el("div", "", "challenge-actions");
    details.append(title, el("small", info));
    controls.append(open);
    entry.append(details, controls);
    return entry;
  }
  const facts = g => [g.map === "Islets" ? "Islets · " + (g.league === "minute" ? "1 Minute" : "Fast") : g.map,
    g.rated ? "Rated" : "Unrated", "Round " + Math.max(1, g.round)];
  function person(g) {
    const name = el("a", g.opponent);
    name.href = PlayerAccount.profileUrl(g.opponentId);
    const open = el("a", g.yourTurn ? "Play your turn" : "View game", g.yourTurn ? "your-turn" : "");
    open.href = "play.html?match=" + encodeURIComponent(g.id);
    return row(name, [...facts(g), g.yourTurn ? "Your turn" : "Opponent’s turn"].join(" · "), open);
  }
  function bot(g) {
    // A bot the arena's PC hosts plays its game as a match, which the site keeps.
    if (g.hosted) {
      const open = el("a", g.yourTurn ? "Play your turn" : "View game", g.yourTurn ? "your-turn" : "");
      open.href = "play.html?match=" + encodeURIComponent(g.id);
      return row(el("strong", g.opponent), [...facts(g), g.yourTurn ? "Your turn" : "Its turn"].join(" · "), open);
    }
    const open = el("a", "Resume");
    open.href = "play.html?resume=" + encodeURIComponent(g.id);
    return row(el("strong", g.opponent), [...facts(g), "Last played " + date.format(g.updatedAt)].join(" · "), open);
  }
  async function refresh() {
    const v = version, token = session.token;
    try {
      const r = await fetch("/api/account/games", { headers: { Authorization: "Bearer " + token }, cache: "no-store" });
      if (r.status === 401) PlayerAccount.invalidate(token);
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || "Could not load your games.");
      if (v !== version) return;
      const people = data.games.filter(g => g.multiplayer), bots = data.games.filter(g => !g.multiplayer);
      $("people").replaceChildren(...people.map(person));
      $("bots").replaceChildren(...bots.map(bot));
      $("people-section").hidden = !people.length;
      $("bots-section").hidden = !bots.length;
      $("notice").textContent = data.games.length ? "" : "No games in progress. Start a new game, or challenge a player.";
    } catch (e) {
      if (v === version) $("notice").textContent = e.message;
    }
  }
  function load() {
    version++;
    session = PlayerAccount.session;
    const active = session && !session.local;
    $("lists").hidden = !active;
    $("sign-in").hidden = !!active || PlayerAccount.local;
    $("challenge").hidden = PlayerAccount.local;
    $("notice").textContent = active ? "" : PlayerAccount.local ? "Games are kept on the hosted site. Here you can start a new one." : "Log in to see your games.";
    if (active) refresh();
  }
  $("sign-in").onclick = () => PlayerAccount.requireUser().catch(() => {});
  PlayerAccount.ready.then(() => { load(); window.addEventListener("bitbath-account", load); });
  const poll = () => { if (session?.token && !session.local && !document.hidden) refresh(); };
  setInterval(poll, 10000);
  window.addEventListener("focus", poll);
})();
