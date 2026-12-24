// Local autoplay spectators share the regular replay viewer and its navigation.
(() => {
  "use strict";
  const V = window.bitbathViewer, v = V.state, $ = V.$;
  const arena = $("arena");
  arena.classList.add("watching");
  const title = $("matchup");
  const status = document.createElement("span");
  status.id = "watch-status";
  status.setAttribute("role", "status");
  const follow = document.createElement("button");
  follow.id = "watch-follow";
  follow.type = "button";
  follow.hidden = true;
  $("game-menu").after(status, title, follow, $("rules-button"));
  arena.querySelector(".brand").removeAttribute("href");
  $("empty").firstElementChild.textContent = "Waiting for an autoplay game…";
  document.title = "Watch autoplay · Bitbath";
  let game = "", version = "", pending, paused = false, online = false;

  function display() {
    const data = pending || {};
    const latest = v.replay?.turns.at(-1);
    const players = v.replay?.header.players;
    const next = players?.[latest ? 2 - latest.player : 0];
    const between = !data.game || data.game !== game;
    const live = online && data.running && !between && !v.replay?.result;
    status.classList.toggle("on", live && !paused);
    const label = paused ? "Paused" : data.running === false ? "Stopped" : !online ? "Reconnecting…"
      : data.reviewing ? "Reviewing" : between ? "Waiting" : v.replay.result ? "Finished" : "Live";
    if (status.textContent !== label) status.textContent = label;
    follow.hidden = !game;
    const action = paused ? "Go live" : "Pause live";
    if (follow.textContent !== action) follow.textContent = action;
    if (!players) return;
    const round = latest ? latest.round + Number(latest.player === 2) : 1;
    const detail = paused ? "Replay" : live ? "Round " + round + " · " + next.name + " to move"
      : data.games + " rated this run";
    title.textContent = detail + " · Seed " + v.replay.header.seed;
    $("summary-title").textContent = live ? "Last turn" : "This turn";
  }

  async function apply() {
    if (!pending?.replay || paused || version === pending.version) return;
    const data = pending;
    const refresh = data.game === game;
    if (!await V.open(data.replay, true, refresh)) return;
    game = data.game;
    version = data.version;
    document.title = v.replay.header.players.map(p => p.name).join(" vs ") + " · Autoplay";
    if (refresh) return;
    const pair = document.createElement("span");
    pair.id = "watch-pair";
    v.replay.header.players.forEach((p, i) => {
      const player = document.createElement("b");
      player.textContent = p.name;
      player.style.color = "var(--p" + (i + 1) + ")";
      if (i) pair.append(" vs ");
      pair.append(player);
      if (data.seats[i]) pair.append(" " + data.seats[i].elo);
    });
    if ($("watch-pair")) $("watch-pair").replaceWith(pair);
    else status.after(pair);
  }

  // Browsing earlier turns holds this board even across a change of game.
  function checkPosition() {
    if (!paused && game && (v.pos < v.steps || v.playing)) {
      paused = true;
      display();
    }
  }
  follow.onclick = async () => {
    if (paused) {
      if (v.playing) $("play").click();
      V.setPos(v.steps);
      paused = false;
      await apply();
    } else paused = true;
    display();
  };
  for (const event of ["click", "input", "keydown", "pointerup"]) {
    document.addEventListener(event, checkPosition);
  }
  $("board").addEventListener("drop", e => {
    e.preventDefault();
    e.stopImmediatePropagation();
    $("board").classList.remove("dragging");
  }, true);

  async function poll() {
    try {
      const since = pending?.version || "";
      const response = await fetch("/api/autoplay?since=" + encodeURIComponent(since),
        { cache: "no-store", signal: AbortSignal.timeout(6000) });
      if (!response.ok) throw new Error("Spectator feed unavailable");
      const data = await response.json();
      if (data.version && data.version === since) data.replay = pending.replay;
      pending = data;
      online = true;
      checkPosition();
      await apply();
    } catch {
      online = false;
    } finally {
      display();
      setTimeout(poll, 2000);
    }
  }
  poll();
})();
