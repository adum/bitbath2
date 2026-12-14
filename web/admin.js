"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const number = new Intl.NumberFormat();
  const clock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit", second: "2-digit" });
  const modes = document.querySelectorAll("[data-rating]");
  const expired = "Session expired. Unlock again to see the latest games.";
  let rating = "all", offset = 0, limit = 25, version = 0, timer, worker;
  const positions = new Map();

  function locked(message = "") {
    version++;
    clearTimeout(timer);
    worker?.terminate();
    worker = null;
    positions.clear();
    $("rows").replaceChildren();
    $("player").replaceChildren(new Option("All players", ""));
    $("count").textContent = $("notice").textContent = $("updated").textContent = $("page").textContent = "";
    $("lock").hidden = $("dashboard").hidden = true;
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
    locked();
    $("unlock").disabled = true;
    try {
      await request("session", { method: "DELETE" });
    } catch {
      $("login-error").textContent = "Could not end the session. Reconnect and try locking again.";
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
    worker.postMessage({ id: game.id, seat: game.seat, updatedAt: game.updatedAt, admin: true });
  }

  function gameRow(game) {
    const row = document.createElement("tr");
    const cell = (text, css = "") => {
      const td = row.insertCell();
      td.textContent = text;
      td.className = css;
      return td;
    };
    function name(text, seat) {
      const td = cell(text);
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
    cell(game.source);
    cell(game.map);
    cell(game.rated ? "Rated" : "Unrated", game.rated ? "" : "muted");
    cell(game.round || "Setup");
    summarize(game, cell("…"), cell("…"));
    const time = document.createElement("time");
    time.textContent = age(game.updatedAt);
    time.dateTime = new Date(game.updatedAt).toISOString();
    time.title = "Last saved " + new Date(game.updatedAt).toLocaleString() + "\nStarted " + new Date(game.startedAt).toLocaleString();
    cell("").append(time);
    const view = document.createElement("a");
    view.href = "play.html?" + new URLSearchParams({ position: "latest", replay: "/api/admin/games/" + game.id + "/replay" });
    view.target = "_blank";
    view.rel = "noopener noreferrer";
    view.textContent = "View ↗";
    view.setAttribute("aria-label", "View " + game.player + " vs " + game.opponent + ", round " + game.round + " in a new tab");
    cell("").append(view);
    return row;
  }

  function display(data, player) {
    $("login").hidden = true;
    $("dashboard").hidden = $("lock").hidden = false;
    clearTimeout(timer);
    timer = setTimeout(() => locked(expired), data.sessionMs);
    $("count").textContent = number.format(data.total);
    $("updated").textContent = "Updated " + clock.format(new Date());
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
    const params = new URLSearchParams({ player, rating, offset, order: $("order").value });
    $("refresh").disabled = true;
    try {
      const data = await request("games?" + params);
      if (v !== version) return;
      if (offset && offset >= data.total) return restart();
      display(data, player);
    } catch (error) {
      if (v !== version) return;
      if (error.status === 401) locked(signedIn || !$("dashboard").hidden ? expired : "");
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
  setInterval(poll, 30000);
  document.addEventListener("visibilitychange", poll);
  window.addEventListener("pagehide", () => locked());
  window.addEventListener("pageshow", event => { if (event.persisted) refresh(); });
  refresh();
})();
