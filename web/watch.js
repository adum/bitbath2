// Local autoplay spectators share the regular replay viewer and its navigation.
(() => {
  "use strict";
  const V = window.bitbathViewer, v = V.state, $ = V.$;
  const arena = $("arena");
  arena.classList.add("watching");
  const watch = v.watch = { player: 0, round: 1, paused: false, types: [] };
  const title = $("matchup");
  const status = document.createElement("span");
  status.id = "watch-status";
  status.setAttribute("role", "status");
  function timer(id, label) {
    const el = document.createElement("span");
    el.id = id;
    el.setAttribute("role", "timer");
    el.setAttribute("aria-label", label);
    el.title = label;
    return el;
  }
  const clocks = document.createElement("span");
  clocks.id = "watch-clocks";
  const thinking = document.createElement("span");
  thinking.id = "watch-thinking";
  thinking.hidden = true;
  const thinker = document.createElement("b");
  const turnClock = timer("watch-turn-clock", "Time on the current turn");
  thinking.append(thinker, " thinking ", turnClock);
  const clock = timer("watch-clock", "Elapsed game time");
  clock.hidden = true;
  clocks.append(thinking, clock);
  const follow = document.createElement("button");
  follow.id = "watch-follow";
  follow.type = "button";
  follow.hidden = true;
  $("game-menu").after(status, title, clocks, follow, $("rules-button"));
  arena.querySelector(".brand").removeAttribute("href");
  $("empty").firstElementChild.textContent = "Waiting for an autoplay game…";
  document.title = "Watch autoplay · Bitbath";
  let game = "", version = "", pending, paused = false, online = false;
  let startedAt, finishedAt, turnStartedAt;

  function showTime(el, ms, showHours = false) {
    const seconds = Math.max(0, Math.floor(ms / 1000));
    const parts = [Math.floor(seconds / 60) % 60, seconds % 60];
    if (showHours || seconds >= 3600) parts.unshift(Math.floor(seconds / 3600));
    const time = parts.map(n => String(n).padStart(2, "0")).join(":");
    if (el.textContent !== time) el.textContent = time;
  }

  function tick() {
    const now = Date.now();
    if (startedAt) showTime(clock, (finishedAt ?? now) - startedAt, true);
    if (turnStartedAt) showTime(turnClock, now - turnStartedAt);
  }

  // Viewers already running before timestamps were added still have the last
  // write time (nanoseconds) and the time spent on each completed turn.
  function legacyTiming(data) {
    const written = Math.floor(Number(data.version.split("-").at(-1)) / 1e6);
    if (!written) return;
    const rows = data.replay.split("\n").map(line => JSON.parse(line));
    const last = rows.at(-1);
    data.startedAt ??= written - rows.reduce((ms, row) => ms + (row.used_ms || 0), 0);
    if (!data.running || last.type === "result") data.finishedAt ??= written;
    else if (!("turn" in data)) data.turn = { player: last.type === "turn" ? 3 - last.player : 1, startedAt: written };
  }

  function botTypes(data) {
    // Already-running viewers only have the fixture IDs, not the seat types.
    const ids = data.game.replace(/^.*?-auto-\d+-/, "").split("-vs-");
    return [0, 1].map(i => {
      let type = data.seats[i]?.type;
      if (!type && ids.length === 2) {
        const id = ids[i];
        type = id.startsWith("agent-") ? "agent" : id.endsWith("-hand") ? "reasoning-eval"
          : RankedMaps.board("islets", "minute").rows.some(row => row.bot === id) ? "reference" : "code";
      }
      return BitbathLeagues.types[type]?.[0] || "";
    });
  }

  function display() {
    const data = pending || {};
    const latest = v.replay?.turns.at(-1);
    const players = v.replay?.header.players;
    const between = !data.game || data.game !== game;
    // Pausing the board doesn't pause the referee. Keep the old game's
    // duration if another game starts while the spectator is rewound.
    if (!between) {
      startedAt = data.startedAt;
      finishedAt = data.finishedAt;
    }
    if (between) finishedAt ??= Date.now();
    clock.hidden = !startedAt;
    const live = online && data.running && !between && !data.reviewing && !finishedAt && !v.replay?.result;
    // Follow the referee's active player even when the displayed board is rewound.
    const turn = live ? data.turn : null;
    turnStartedAt = turn?.startedAt;
    thinking.hidden = !turn;
    if (turn) {
      thinker.textContent = players[turn.player - 1].name;
      thinker.style.color = "var(--p" + turn.player + ")";
    }
    tick();
    status.classList.toggle("on", live && !paused);
    const label = paused ? "Paused" : data.running === false ? "Stopped" : !online ? "Reconnecting…"
      : data.reviewing ? "Reviewing" : between ? "Waiting" : v.replay.result ? "Finished" : "Live";
    if (status.textContent !== label) status.textContent = label;
    follow.hidden = !game;
    const action = paused ? "Go live" : "Pause live";
    if (follow.textContent !== action) follow.textContent = action;
    if (!players) return;
    const round = latest ? latest.round + Number(latest.player === 2) : 1;
    const player = turn?.player || 0;
    if (watch.player !== player || watch.round !== round || watch.paused !== paused) {
      Object.assign(watch, { player, round, paused });
      V.updateSide();
    }
    const detail = paused ? "Replay" : live ? "Round " + round
      : data.games + " rated this run";
    title.textContent = detail + " · Seed " + v.replay.header.seed;
  }

  async function apply() {
    if (!pending?.replay || paused || version === pending.version) return;
    const data = pending;
    const refresh = data.game === game;
    if (!refresh) watch.types = botTypes(data);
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
      if (watch.types[i]) pair.append(" (" + watch.types[i] + ")");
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
      if (data.replay && (!data.startedAt || !("turn" in data))) legacyTiming(data);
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
