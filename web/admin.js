"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const number = new Intl.NumberFormat();
  const clock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit", second: "2-digit" });
  const modes = document.querySelectorAll("[data-rating]");
  const queue = new URLSearchParams(location.search).get("view") === "queue";
  const expired = "Session expired. Unlock again to see the latest games.";
  let rating = "all", offset = 0, limit = 25, version = 0, timer, worker;
  const positions = new Map();
  $(queue ? "queue-link" : "games-link").setAttribute("aria-current", "page");
  if (queue) {
    document.title = "Bot queue | Bitbath admin";
    $("heading").textContent = $("login").querySelector("h1").textContent = "Bot queue";
    $("unlock").textContent = "Unlock queue";
  }

  function locked(message = "") {
    version++;
    clearTimeout(timer);
    worker?.terminate();
    worker = null;
    positions.clear();
    $("rows").replaceChildren();
    $("pending").replaceChildren();
    $("waiting").textContent = "";
    $("queue").hidden = $("empty").hidden = $("queue-note").hidden = true;
    for (const node of document.querySelectorAll(".hosts .status, .hosts p")) {
      node.textContent = "";
      delete node.dataset.state;
    }
    $("player").replaceChildren(new Option("All players", ""));
    $("count").textContent = $("notice").textContent = $("updated").textContent = $("page").textContent = "";
    $("admin-nav").hidden = $("lock").hidden = $("dashboard").hidden = true;
    $("account-denied").hidden = !PlayerAccount.session || !!PlayerAccount.adminSession;
    $("account-prompt").hidden = !$("account-denied").hidden;
    $("login").hidden = false;
    $("login-error").textContent = message;
    $("token").value = "";
    $("token").focus();
    offset = 0;
  }

  async function request(path, options) {
    const response = await fetch("/api/admin/" + path, { cache: "no-store", redirect: "error", ...options });
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(data.error || "Could not load games.");
      error.status = response.status;
      throw error;
    }
    return data;
  }

  $("login").onsubmit = async event => {
    event.preventDefault();
    const token = $("token").value.trim();
    $("token").value = "";
    $("login-error").textContent = "";
    $("unlock").disabled = true;
    try {
      await request("session", { method: "POST", headers: { Authorization: "Bearer " + token } });
      await refresh(true);
    } catch (error) {
      locked(error.message);
    } finally {
      $("unlock").disabled = false;
    }
  };
  $("lock").onclick = async () => {
    const session = PlayerAccount.adminSession;
    locked();
    $("unlock").disabled = true;
    try {
      await request("session", { method: "DELETE" });
      if (session) await PlayerAccount.logout(session.token);
    } catch {
      $("login-error").textContent = "Could not end the session. Reconnect and try again.";
    } finally {
      $("unlock").disabled = false;
    }
  };

  function age(ms) {
    const minutes = Math.floor((Date.now() - ms) / 60000);
    if (minutes < 1) return "Just now";
    if (minutes < 60) return minutes + "m ago";
    if (minutes < 1440) return Math.floor(minutes / 60) + "h ago";
    return Math.floor(minutes / 1440) + "d ago";
  }

  // Reuse the scoreboard's local replay engine. An unchanged game needs no
  // additional replay download when the list refreshes.
  function summarize(game, cities, army) {
    const render = data => {
      cities.textContent = data?.cities?.join("–") ?? "—";
      army.textContent = data?.army?.map(n => number.format(n)).join("–") ?? "—";
    };
    const old = positions.get(game.id);
    if (old?.updatedAt === game.updatedAt) {
      old.render = render;
      if (old.data) render(old.data);
      return;
    }
    if (!worker) {
      try { worker = new Worker("scoreboard-position.js"); }
      catch { render(null); return; }
      worker.onmessage = ({ data }) => {
        if (data.expired) return locked(expired);
        const entry = positions.get(data.id);
        if (entry?.updatedAt !== data.updatedAt) return;
        entry.data = data;
        entry.render(data);
        if (data.error) positions.delete(data.id);
      };
      worker.onerror = () => {
        for (const entry of positions.values()) if (!entry.data) entry.render(null);
        worker.terminate();
        worker = null;
        positions.clear();
      };
    }
    positions.set(game.id, { updatedAt: game.updatedAt, render });
    worker.postMessage({ id: game.id, seat: game.seat, updatedAt: game.updatedAt, admin: true,
      token: PlayerAccount.adminSession?.token });
  }

  function viewLink(game) {
    const view = document.createElement("a");
    view.href = "play.html?" + new URLSearchParams({ position: "latest", replay: "/api/admin/games/" + game.id + "/replay" });
    view.target = "_blank";
    view.rel = "noopener noreferrer";
    view.textContent = "View ↗";
    view.setAttribute("aria-label", "View " + game.player + " vs " + game.opponent + ", round " + game.round + " in a new tab");
    return view;
  }

  function cell(row, text, css = "") {
    const td = row.insertCell();
    td.textContent = text;
    td.className = css;
    return td;
  }

  function gameRow(game) {
    const row = document.createElement("tr");
    function name(text, seat) {
      const td = cell(row, text);
      td.title = text;
      if (game.activeSeat === seat) {
        const dot = document.createElement("span");
        dot.className = "dot";
        td.prepend(dot);
        td.title += " to move";
        td.setAttribute("aria-label", td.title);
      }
    }
    name(game.player, game.seat);
    name(game.opponent, 3 - game.seat);
    cell(row, game.source);
    cell(row, game.map);
    cell(row, game.rated ? "Rated" : "Unrated", game.rated ? "" : "muted");
    cell(row, game.round || "Setup");
    summarize(game, cell(row, "…"), cell(row, "…"));
    const time = document.createElement("time");
    time.textContent = age(game.updatedAt);
    time.dateTime = new Date(game.updatedAt).toISOString();
    time.title = "Last saved " + new Date(game.updatedAt).toLocaleString() + "\nStarted " + new Date(game.startedAt).toLocaleString();
    row.insertCell().append(time);
    row.insertCell().append(viewLink(game));
    return row;
  }

  function duration(ms) {
    const seconds = Math.max(0, Math.floor(ms / 1000));
    const minutes = Math.floor(seconds / 60), hours = Math.floor(minutes / 60);
    if (seconds < 60) return seconds + "s";
    if (minutes < 60) return minutes + "m " + seconds % 60 + "s";
    if (hours < 24) return hours + "h " + minutes % 60 + "m";
    return Math.floor(hours / 24) + "d " + hours % 24 + "h";
  }

  function displayQueue({ games, hosts, now }) {
    const labels = { online: "Online", offline: "Offline", unavailable: "Bot not hosted" };
    $("pending").replaceChildren(...games.map(game => {
      const row = document.createElement("tr");
      cell(row, game.player).title = game.player;
      const bot = cell(row, game.opponent);
      bot.title = game.opponent + " (" + game.bot + ")";
      if (game.bot !== game.opponent.toLowerCase()) {
        const id = document.createElement("small");
        id.textContent = game.bot;
        bot.append(id);
      }
      cell(row, game.league === "minute" ? "1 Minute" : "Fast");
      const status = cell(row, labels[game.status], "status");
      status.dataset.state = game.status;
      if (game.status === "unavailable") status.title = "The host is online but isn’t offering this bot.";
      cell(row, game.map);
      cell(row, game.rated ? "Rated" : "Unrated");
      cell(row, game.round);
      cell(row, duration(now - game.updatedAt), "elapsed").title = "Waiting since " + new Date(game.updatedAt).toLocaleString();
      row.insertCell().append(viewLink(game));
      return row;
    }));
    $("empty").hidden = !!games.length;
    $("queue-note").hidden = !games.length;
    for (const { league, online, seenAt } of hosts) {
      const panel = $(league);
      const state = panel.querySelector(".status");
      state.dataset.state = online ? "online" : "offline";
      state.textContent = labels[state.dataset.state];
      const count = games.filter(g => g.league === league).length;
      panel.querySelector("p").textContent = count + " waiting · " +
        (seenAt ? "Last check-in " + duration(now - seenAt) + " ago" : "No check-in yet");
    }
  }

  for (const button of document.querySelectorAll(".command button")) button.onclick = async () => {
    const code = button.previousElementSibling;
    try {
      await navigator.clipboard.writeText(code.textContent);
      button.textContent = "Copied";
    } catch {
      window.getSelection().selectAllChildren(code);
      button.textContent = "Selected";
    }
    setTimeout(() => { button.textContent = "Copy"; }, 2000);
  };

  function display(data, player) {
    $("login").hidden = true;
    $("admin-nav").hidden = $("dashboard").hidden = $("lock").hidden = false;
    $("lock").textContent = PlayerAccount.adminSession ? "Log out" : "Lock";
    $("games").hidden = queue;
    $("queue").hidden = !queue;
    clearTimeout(timer);
    timer = setTimeout(() => locked(expired), data.sessionMs);
    $("waiting").textContent = data.waiting ? number.format(data.waiting) : "";
    $("count").textContent = number.format(queue ? data.games.length : data.total);
    $("updated").textContent = "Updated " + clock.format(new Date());
    $("notice").textContent = "";
    if (queue) return displayQueue(data);
    const choices = data.players.map(p => new Option(p.name + " (" + p.games + ")", p.id));
    if (player && !data.players.some(p => p.id === player)) choices.push(new Option("No remaining games", player));
    $("player").replaceChildren(new Option("All players", ""), ...choices);
    $("player").value = player;
    $("notice").textContent = data.total ? "" : data.players.length ? "No games match these filters." : "No games in progress.";
    for (const id of positions.keys()) if (!data.games.some(g => g.id === id)) positions.delete(id);
    $("rows").replaceChildren(...data.games.map(gameRow));
    limit = data.limit;
    $("paging").hidden = data.total <= limit;
    $("previous").disabled = !offset;
    $("next").disabled = offset + limit >= data.total;
    $("page").textContent = (offset + 1) + "–" + (offset + data.games.length) + " of " + data.total;
  }

  async function refresh(signedIn = false) {
    const v = ++version, player = $("player").value;
    const session = PlayerAccount.adminSession;
    const params = new URLSearchParams({ player, rating, offset, order: $("order").value });
    $("refresh").disabled = true;
    try {
      const data = await request(queue ? "queue" : "games?" + params, session ?
        { headers: { Authorization: "Bearer " + session.token }, credentials: "omit" } : {});
      if (v !== version) return;
      if (offset && offset >= data.total) return restart();
      display(data, player);
    } catch (error) {
      if (v !== version) return;
      if (error.status === 401 && session) PlayerAccount.invalidate(session.token);
      else if (error.status === 401) locked(signedIn || !$("dashboard").hidden ? expired : "");
      else if ($("dashboard").hidden || error.status === 503) locked(error.message);
      else $("notice").textContent = "Refresh failed. " + error.message;
    } finally {
      if (v === version) $("refresh").disabled = false;
    }
  }

  function restart() { offset = 0; return refresh(); }
  $("player").onchange = $("order").onchange = restart;
  for (const button of modes) button.onclick = () => {
    rating = button.dataset.rating;
    for (const other of modes) other.setAttribute("aria-pressed", String(button === other));
    restart();
  };
  $("previous").onclick = () => { offset = Math.max(0, offset - limit); refresh(); };
  $("next").onclick = () => { offset += limit; refresh(); };
  $("refresh").onclick = () => refresh();
  function poll() {
    if (!document.hidden && !$("dashboard").hidden && !$("refresh").disabled) refresh();
  }
  setInterval(poll, queue ? 10000 : 30000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && PlayerAccount.adminSession && $("dashboard").hidden) refresh();
    else poll();
  });
  window.addEventListener("pagehide", () => locked());
  window.addEventListener("pageshow", event => { if (event.persisted) refresh(); });
  PlayerAccount.ready.then(() => {
    window.addEventListener("bitbath-account", () => { locked(); refresh(); });
    refresh();
  });
})();
