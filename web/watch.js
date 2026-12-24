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
  const clock = document.createElement("span");
  clock.id = "watch-clock";
  clock.setAttribute("role", "timer");
  clock.setAttribute("aria-label", "Elapsed game time");
  clock.title = "Elapsed game time";
  clock.hidden = true;
  const follow = document.createElement("button");
  follow.id = "watch-follow";
  follow.type = "button";
  follow.hidden = true;
  $("game-menu").after(status, title, clock, follow, $("rules-button"));
  arena.querySelector(".brand").removeAttribute("href");
  $("empty").firstElementChild.textContent = "Waiting for an autoplay game…";
  document.title = "Watch autoplay · Bitbath";
  let game = "", version = "", pending, paused = false, online = false;
  let startedAt, finishedAt;

  function tick() {
    clock.hidden = !startedAt;
    if (clock.hidden) return;
    const seconds = Math.max(0, Math.floor(((finishedAt ?? Date.now()) - startedAt) / 1000));
    const time = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
      .map(n => String(n).padStart(2, "0")).join(":");
    if (clock.textContent !== time) clock.textContent = time;
  }

  // Viewers already running before timestamps were added still have the last
  // write time (nanoseconds) and the time spent on each completed turn.
  function legacyTiming(data) {
    const written = Math.floor(Number(data.version.split("-").at(-1)) / 1e6);
    if (!written) return;
    const rows = data.replay.split("\n").map(line => JSON.parse(line));
    data.startedAt = written - rows.reduce((ms, row) => ms + (row.used_ms || 0), 0);
    if (!data.running || rows.at(-1).type === "result") data.finishedAt = written;
  }

  function display() {
    const data = pending || {};
    const latest = v.replay?.turns.at(-1);
    const players = v.replay?.header.players;
    const next = players?.[latest ? 2 - latest.player : 0];
    const between = !data.game || data.game !== game;
    // Pausing the board doesn't pause the referee. Keep the old game's
    // duration if another game starts while the spectator is rewound.
    if (!between) {
      startedAt = data.startedAt;
      finishedAt = data.finishedAt;
    }
    if (between) finishedAt ??= Date.now();
    tick();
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
      if (data.replay && !data.startedAt) legacyTiming(data);
      pending = data.version && data.version === since ? { ...pending, ...data } : data;
      if (!pending.running) pending.finishedAt ??= Date.now();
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
  setInterval(tick, 1000);
  poll();
})();
