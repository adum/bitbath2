/* global BitbathLeagues, TypeTips, RankedMaps, ISLETS_STANDINGS, ISLETS_HAND_STANDINGS, ISLETS_AGENT_STANDINGS, MICRO_STANDINGS, BitbathBotIndex, BitbathBots, RatingHistory, PlayerAccount */
"use strict";
// A bot's page: where it stands on a map's leaderboard, how it does against
// each other bot, its tournament games with their replays (site/arena.mjs),
// and the games people played against it on the Play page. A model that
// plays Islets by hand (bench/rated.py) has the same page: its rating from
// its games against the leaderboard's bots, and those games.
(() => {
  const $ = id => document.getElementById(id);
  const query = new URLSearchParams(location.search);
  const micro = query.get("map") === "micro";
  const map = micro ? "micro" : "islets";
  const L = BitbathLeagues;
  const league = query.has("archive") ? "fast" : L.pageLeague(query);
  const id = L.profileId(query.get("id") || "", league);
  const board = RankedMaps.board(map, league);
  const index = typeof BitbathBotIndex === "undefined" ? null : BitbathBotIndex;
  const mapName = micro ? "Micro" : "Islets · " + L.names[league];
  const context = new URLSearchParams({ map, league });
  const back = "index.html?" + context;
  document.querySelector("nav a").href = back;
  for (const a of document.querySelectorAll('nav a[href="play.html"], nav a[href="humans.html"], nav [data-challenges]'))
    a.search = context.toString();
  const models = micro ? [] : BitbathBots.modelPlayers(board,
    typeof ISLETS_HAND_STANDINGS === "undefined" ? null : ISLETS_HAND_STANDINGS,
    typeof ISLETS_AGENT_STANDINGS === "undefined" ? null : ISLETS_AGENT_STANDINGS);
  const model = query.has("archive") ? models.find(row => row.id === id) : null;
  const agent = model?.kind === "agent";
  const number = new Intl.NumberFormat("en-US");
  const pct = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 1 });
  const date = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
  const PAGE = 40;
  const LANGUAGES = { python: "Python", rust: "Rust", "c++": "C++", javascript: "JavaScript", go: "Go" };
  // How a game ended (SPEC §6.4), as the bot won or lost it.
  const ENDINGS = {
    elimination: ["Took every city", "Lost every city"],
    cities: ["More cities at the limit", "Fewer cities at the limit"],
    army: ["Bigger army at the limit", "Smaller army at the limit"],
    draw: ["Even at the limit", "Even at the limit"],
    crash: ["Opponent crashed", "Crashed"], memory: ["Opponent ran out of memory", "Ran out of memory"],
    hang: ["Opponent too slow", "Too slow"], init: ["Opponent never ready", "Never ready"],
  };
  const RESULTS = { win: "Win", loss: "Loss", draw: "Draw" };
  // Where a model that plays by hand on an account is reached.
  const ACCOUNTS = { codex: "OpenAI's Codex on a ChatGPT plan", "claude-code": "Anthropic's Claude Code on a Claude plan" };

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  /** A link to another bot's page, under the name the leaderboard gives it. */
  function botLink(other, bots) {
    const link = el("a", bots.get(other)?.name ?? BitbathBots.name(other));
    link.href = BitbathBots.page(other, map, league);
    return link;
  }
  const indexedBot = other => index?.bots.find(b => b.id === other && (b.maps === "any" || b.maps.includes(map)));
  function opponentType(other, bots) {
    const bot = bots.get(other);
    return bot?.type ?? L.botType(bot?.kind ?? indexedBot(other)?.kind ?? models.find(p => p.id === other)?.kind);
  }
  function opponentCells(row, link, type) {
    const name = row.insertCell();
    name.className = "opponent";
    name.append(link);
    const cell = row.insertCell();
    cell.className = "opponent-type";
    if (type) {
      const label = TypeTips.button(type);
      label.prepend(BitbathBots.icon(type));
      cell.append(label);
    } else cell.textContent = "—";
    return name;
  }
  const winRate = b => {
    const games = b.wins + b.draws + b.losses;
    return games ? pct.format(b.wins / games) + " of " + number.format(games) + " games won" : "No games";
  };
  /** A table with these headings, in the page's scrolling wrapper. */
  function table(headings, className) {
    const wrap = el("div", null, "table-scroll");
    const t = el("table", null, "human-table " + className);
    const head = t.createTHead().insertRow();
    for (const h of headings) head.append(el("th", h));
    wrap.append(t);
    return { wrap, body: t.createTBody() };
  }

  let field;
  async function leaderboard() {
    try {
      field = await L.load(map, league, AbortSignal.timeout(15000));
    } catch {
      field = L.rank(L.field(map, league));
    }
    return new Map(field.filter(p => !p.account).map(p => [p.id, p]));
  }

  async function games(indexed) {
    const params = new URLSearchParams(model ? { season: model.season } : { map, league });
    if (indexed?.play_page) params.set("name", indexed.name);
    const response = await fetch("/api/arena/bots/" + encodeURIComponent(id) + "?" + params, { cache: "no-store" });
    if (!response.ok) throw new Error("Couldn't load its games.");
    return response.json();
  }

  function autoplaySettings(bot, origin) {
    const status = el("span");
    origin.append(status);
    const panel = $("autoplay-settings"), form = $("autoplay-form"), result = $("autoplay-result");
    const enabled = $("autoplay-enabled"), effort = $("autoplay-effort"), save = form.querySelector("button");
    const options = bot.efforts ?? [];
    for (const value of options) effort.add(new Option(value, value));
    $("effort-label").hidden = !options.length;
    function show() {
      status.className = bot.disabled ? "disabled-badge" : "";
      status.textContent = bot.disabled ? "Matchmaking disabled" :
        bot.autoplayEffort ? " · " + bot.autoplayEffort + " reasoning effort" : "";
      enabled.checked = !bot.disabled;
      effort.value = bot.autoplayEffort ?? "";
      save.disabled = true;
      panel.hidden = !PlayerAccount.adminSession;
    }
    show();
    window.addEventListener("bitbath-account", show);
    form.onchange = () => {
      result.textContent = "";
      save.disabled = enabled.checked === !bot.disabled && effort.value === (bot.autoplayEffort ?? "");
    };
    form.onsubmit = async event => {
      event.preventDefault();
      const session = PlayerAccount.adminSession;
      if (!session || save.disabled) return;
      enabled.disabled = effort.disabled = save.disabled = true;
      result.textContent = "Saving…";
      try {
        const response = await fetch("/api/admin/autoplay", {
          method: "POST", headers: { Authorization: "Bearer " + session.token, "Content-Type": "application/json" },
          body: JSON.stringify({ bot: id, disabled: !enabled.checked, effort: effort.value || null }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || "Couldn’t save these settings.");
        Object.assign(bot, data);
        show();
        result.textContent = "Saved for future matches.";
      } catch (error) {
        result.textContent = error.message;
        save.disabled = false;
      } finally {
        enabled.disabled = effort.disabled = false;
      }
    };
  }

  function header(bot, indexed, bots) {
    const title = bot?.name ?? indexed?.name ?? BitbathBots.name(id);
    document.title = title + " | Bitbath";
    $("name").replaceChildren(BitbathBots.badge(agent ? model.model : id), title);
    $("back").href = model ? back + "&view=rules" : back;
    const origin = $("origin");
    const kind = bot?.kind ?? indexed?.kind;
    const type = bot?.type ?? L.botType(kind);
    if (type) origin.append(TypeTips.button(type));
    else if (kind) origin.append(kind);
    if (model) origin.append(" · Historical trial · " + model.limits.seconds / 60 + " min per turn");
    else if (!micro) origin.append(" · " + L.names[league] + (bot && L.locked(bot) ? " · Fixed rating" : ""));
    if (bot?.owner) {
      const owner = el("a", bot.owner);
      owner.href = "player.html?" + new URLSearchParams({ id: bot.ownerId, league });
      origin.append(" by ", owner, ", version " + bot.version);
    }
    if (model?.effort) origin.append(" · reasoning effort: " + model.effort);
    const program = BitbathBots.PROGRAMS[model?.provider];
    const versions = model?.[model.provider];
    if (program) origin.append(" · through " + program + (versions?.length ? " " + versions.join(", ") : ""));
    const language = indexed?.language;
    if (language) origin.append(" · " + (LANGUAGES[language] ?? language));
    if (league === "minute" && type === "reasoning-eval" && bot) autoplaySettings(bot, origin);
    if (agent) {
      $("about").textContent = "This agent plans and gives orders, writes and runs programs, and can study completed games. " +
        "It keeps its code and strategy notes between matches. It has up to " + number.format(model.limits.seconds / 60) +
        " minutes per turn. Its opponents play on the tournament clock.";
      $("about").hidden = false;
      $("games-title").textContent = "Rated agent games";
    } else if (model) {
      $("about").textContent = "It writes no program. Each turn it is shown what a person sees on the Play page and gives " +
        "its units their orders, within " + number.format(model.limits.tokens) + " tokens of output and " +
        model.limits.replies + " replies. It met the leaderboard's bots weakest first, and went on to the next " +
        "group while it took at least half the points." +
        (program ? " It is reached through " + ACCOUNTS[model.provider] + ", with the game's tools in place of " +
          program + "'s own, and is rated apart from the same model behind the API: the two needn't play alike." : "");
      $("about").hidden = false;
      $("games-title").textContent = "Games played by hand";
    } else if (bot || indexed) {
      $("about").textContent = BitbathBots.description(bot ?? indexed, board.season, index?.profiles, indexed?.about) ??
        (league === "minute" && id === L.luna
          ? "GPT‑6 Luna plays through Codex. Its rating combines games at different reasoning efforts."
          : L.types[type][1]);
      $("about").hidden = false;
    }
    if (indexed?.play_page && (league === "fast" || board.rows.some(p => p.bot === id))) {
      $("play-bot").href = "play.html?" + new URLSearchParams({ bot: id, map, league });
      $("play-bot").hidden = false;
    }
    if (!bot) return;
    $("rating-label").textContent = model ? "Historical Elo" : mapName + " Elo";
    $("rating").textContent = number.format(Math.round(bot.rating));
    if (model || bot.deviation != null) $("interval").textContent = "90% range " + bot.interval.join("–") + (bot.provisional ? " · provisional" : "");
    else if (board.anchor?.bot === id && bot.kind !== "guest") $("interval").textContent = "Fixed: the scale's anchor";
    else if (bot.interval) $("interval").textContent = "95%: " + bot.interval.map(Math.round).join("–");
    const all = model ? models.filter(row => row.kind === model.kind) : field;
    const above = all.filter(b => Math.round(b.rating) > Math.round(bot.rating)).length;
    $("rank").textContent = "#" + (above + 1);
    const group = agent ? (all.length === 1 ? " agent" : " agents") : model ? " reasoning trials" : " players";
    $("rank-of").textContent = "of " + all.length + group;
    const record = L.recordFormat([bot]);
    $("record-label").textContent = record.label;
    $("record").textContent = record.format(bot);
    $("win-rate").textContent = winRate(bot);
    if (model) modelStats(bots);
  }

  /** What a model's play took, and the season's bots that the same model wrote. */
  function modelStats(bots) {
    const parts = [];
    if (model.turns) {
      parts.push("A turn took about " + number.format(model.tokens) + " tokens of output and " + number.format(Math.round(model.seconds)) +
        " seconds. " + number.format(model.short) + " of its " + number.format(model.turns) + " turns ran out of budget.");
    }
    if (model.dollars != null) parts.push("A game cost about $" + model.dollars.toFixed(2) + ".");
    $("hand-note").textContent = parts.join(" ");
    $("hand-note").hidden = !parts.length;
    const built = (model.bots ?? []).filter(other => bots.has(other));
    if (!built.length) return;
    const line = $("built");
    line.replaceChildren("Bots this model wrote, on the same scale: ");
    for (const [i, other] of built.entries()) {
      if (i) line.append(", ");
      line.append(botLink(other, bots), " " + number.format(Math.round(bots.get(other).rating)));
    }
    line.hidden = false;
  }

  /** Each opponent's record against this bot, strongest first. */
  function matchups(list, bots, choose) {
    const by = new Map();
    for (const g of list) {
      const m = by.get(g.opponent) ?? { id: g.opponent, wins: 0, draws: 0, losses: 0 };
      m[{ win: "wins", loss: "losses", draw: "draws" }[g.result]]++;
      by.set(g.opponent, m);
    }
    const rating = other => bots.get(other)?.rating ?? -Infinity;
    const rows = [...by.values()].sort((a, b) => rating(b.id) - rating(a.id) || a.id.localeCompare(b.id));
    const record = L.recordFormat(rows);
    const { wrap, body } = table(["Opponent", "Type", "Elo", record.label, "Won", "Games"], "matchups");
    for (const m of rows) {
      const row = body.insertRow();
      const other = bots.get(m.id);
      const name = opponentCells(row, botLink(m.id, bots), opponentType(m.id, bots));
      if (other?.kind === "guest") name.append(el("small", "uploaded"));
      row.insertCell().textContent = other ? number.format(Math.round(other.rating)) : "—";
      row.insertCell().textContent = record.format(m);
      const games = m.wins + m.draws + m.losses;
      row.insertCell().textContent = pct.format(m.wins / games);
      const show = el("button", number.format(games), "link");
      show.type = "button";
      show.title = "Show these games";
      show.onclick = () => { choose(m.id); $("games-title").scrollIntoView({ behavior: "smooth", block: "start" }); };
      row.insertCell().append(show);
    }
    $("matchups").replaceChildren(wrap);
    // A model that plays by hand is rated from its games against uploaded bots too.
    $("matchups-note").hidden = !!model || !rows.some(m => bots.get(m.id)?.kind === "guest") || bots.get(id)?.kind === "guest";
    $("matchups-section").hidden = !rows.length;
  }

  /** The games list, with its filters and a page at a time. */
  function gameList(list, bots, season) {
    if (list.some(g => g.result === "draw")) $("result-filter").add(new Option("Draws", "draw"));
    const hasEffort = list.some(g => g.effort);
    const hasStarts = list.some(g => g.startedAt != null);
    const opponents = [...new Set(list.map(g => g.opponent))]
      .sort((a, b) => (bots.get(b)?.rating ?? -Infinity) - (bots.get(a)?.rating ?? -Infinity) || a.localeCompare(b));
    const order = new Map(opponents.map((other, i) => [other, i]));
    // Keep the tournament order for tied starts and older replays without a timestamp.
    list = [...list].sort((a, b) => (b.startedAt ?? 0) - (a.startedAt ?? 0) ||
      order.get(a.opponent) - order.get(b.opponent) || a.seed - b.seed || a.side - b.side);
    for (const other of opponents) {
      const option = el("option", bots.get(other)?.name ?? BitbathBots.name(other));
      const type = opponentType(other, bots);
      if (type) option.append(" · " + L.types[type][0]);
      option.value = other;
      $("opponent-filter").append(option);
    }
    let shown = PAGE;
    function show() {
      const opponent = $("opponent-filter").value, result = $("result-filter").value;
      const chosen = list.filter(g => (!opponent || g.opponent === opponent) && (!result || g.result === result));
      $("games-count").textContent = number.format(chosen.length) + " game" + (chosen.length === 1 ? "" : "s");
      const headings = ["Map", "Opponent", "Type", "Side", "Result", "Rounds", "How it ended"];
      if (hasEffort) headings.push("Effort");
      if (hasStarts) headings.push("Started");
      const { wrap, body } = table([...headings, ""], "arena-games");
      for (const g of chosen.slice(0, shown)) {
        const row = body.insertRow();
        const seed = row.insertCell();
        seed.textContent = String(g.seed);
        seed.title = mapName + " map for seed " + g.seed;
        opponentCells(row, botLink(g.opponent, bots), opponentType(g.opponent, bots));
        const side = row.insertCell();
        side.textContent = "P" + g.side;
        side.title = g.side === 1 ? "Moved first" : "Moved second";
        const result = row.insertCell();
        result.textContent = RESULTS[g.result];
        result.className = g.result;
        row.insertCell().textContent = String(g.round);
        row.insertCell().textContent = ENDINGS[g.reason]?.[g.result === "loss" ? 1 : 0] ?? g.reason;
        if (hasEffort) row.insertCell().textContent = g.effort ?? "—";
        if (hasStarts) {
          const cell = row.insertCell();
          if (g.startedAt == null) cell.textContent = "—";
          else {
            const start = new Date(g.startedAt);
            const time = el("time", date.format(start));
            time.dateTime = start.toISOString();
            time.title = start.toLocaleString(undefined, { timeZoneName: "short" });
            cell.append(time);
          }
        }
        const replay = el("a", "Replay");
        replay.href = "play.html?" + context + "&replay=" + encodeURIComponent("/api/arena/replays/" + encodeURIComponent(g.season ?? season) + "/" + encodeURIComponent(g.name));
        row.insertCell().append(replay);
      }
      if (!chosen.length) {
        const cell = body.insertRow().insertCell();
        cell.colSpan = headings.length + 1;
        cell.className = "empty-row";
        cell.textContent = "No games match.";
      }
      const parts = [wrap];
      if (chosen.length > shown) {
        const more = el("button", "Show more", "more");
        more.type = "button";
        more.onclick = () => { shown += PAGE * 5; show(); };
        parts.push(more);
      }
      $("games").replaceChildren(...parts);
    }
    $("opponent-filter").onchange = $("result-filter").onchange = () => { shown = PAGE; show(); };
    $("game-filters").hidden = false;
    show();
    return other => { $("opponent-filter").value = other; $("result-filter").value = ""; shown = PAGE; show(); };
  }

  /** The games people finished against it on the Play page, as the bot saw them. */
  function people(list, playable) {
    $("people-section").hidden = !list.length && !playable;
    if (!list.length) {
      $("people-note").textContent = "No one has finished a game against it on the Play page yet.";
      return;
    }
    $("people-note").textContent = "The latest games finished against it on the Play page or through the API.";
    const { wrap, body } = table(["Player", "Type", "Map", "Rounds", "Finished", "Result"], "people-games");
    const flip = { win: "loss", loss: "win", draw: "draw" };
    for (const g of list) {
      const row = body.insertRow();
      const player = el("a", g.player);
      player.href = L.link({id: g.playerId, account: true}, map, league);
      opponentCells(row, player, g.playerType);
      const where = row.insertCell();
      where.append(g.map, el("small", g.rated ? "Rated" : "Unrated"));
      row.insertCell().textContent = String(Math.max(1, g.round));
      row.insertCell().textContent = date.format(g.updatedAt);
      const result = flip[g.outcome];
      const replay = el("a", (RESULTS[result] ?? "Over") + " · Replay");
      replay.href = "play.html?" + context + "&position=latest&replay=" + encodeURIComponent("/api/games/" + g.id + "/replay");
      const cell = row.insertCell();
      cell.className = result ?? "";
      cell.append(replay);
    }
    $("people").replaceChildren(wrap);
  }

  /**
   * Whether the arena's PC hosts the bot for the Play page just now: then
   * people can play it there while the PC is on (README: Hosted bots).
   */
  async function hosted() {
    if (micro) return false;
    try {
      const response = await fetch("/api/hosted?league=" + league, { cache: "no-store" });
      const data = response.ok ? await response.json() : null;
      return !!data?.online && data.bots.some(b => b.id === id && (b.league ?? "fast") === league);
    } catch {
      return false;
    }
  }

  async function load() {
    if (!id) {
      $("status").textContent = "No bot is named in the address.";
      return;
    }
    const indexed = indexedBot(id);
    const request = games(indexed);
    request.catch(() => {});
    const hosting = hosted();
    const bots = await leaderboard();
    const bot = model ?? bots.get(id);
    // Older bookmarks for Fast-only bots and historical trials had no league.
    if (!bot && league === "minute" && !query.has("league")) {
      const url = new URL(location.href);
      url.searchParams.set("league", "fast");
      if (models.some(row => row.id === id)) url.searchParams.set("archive", "1");
      location.replace(url);
      return;
    }
    const elsewhere = (micro ? ISLETS_STANDINGS : MICRO_STANDINGS).rows.some(r => r.bot === id);
    if (!bot && !indexed && !elsewhere) {
      document.title = "Bot not found | Bitbath";
      $("name").textContent = "Bot not found";
      $("back").href = model ? back + "&view=rules" : back;
      $("status").textContent = "No bot called “" + id + "” is on the " + mapName + " leaderboard.";
      return;
    }
    header(bot, indexed, bots);
    // A bot the page can't run itself may be one the arena's PC hosts.
    const playable = !$("play-bot").hidden || await hosting;
    if (playable && !indexed?.play_page) {
      $("play-bot").href = "play.html?" + new URLSearchParams({ bot: "hosted:" + id, map: "islets", league });
      $("play-bot").hidden = false;
    }
    if (!bot) {
      $("status").textContent = "This bot isn't on the " + mapName + " leaderboard" +
        (elsewhere ? ", but it is on the " + (micro ? "Islets" : "Micro") + " one." : ".");
      if (elsewhere) {
        const there = el("a", " See it there.");
        there.href = BitbathBots.page(id, micro ? "islets" : "micro");
        $("status").append(there);
      }
      if (!indexed) return;
    } else {
      $("status").hidden = true;
    }
    $("details").hidden = false;
    for (const part of $("details").querySelectorAll(".profile-stats")) part.hidden = !bot;
    let data;
    try {
      data = await request;
    } catch (error) {
      $("games-note").textContent = agent && location.protocol === "file:"
        ? "Open a saved replay.bbr on the Play page to watch a local game."
        : error.message + " Reload the page to try again.";
      return;
    }
    if (bot && data.ratingHistory?.length) {
      const ladder = micro ? "micro" : league === "minute" ? "minute" : "islets";
      RatingHistory.show({ [ladder]: data.ratingHistory }, ladder, { bot: true, upload: bot.kind === "guest" && league === "fast" });
    }
    const list = data.games.map(g => {
      const side = g.p1 === id ? 1 : 2;
      return { ...g, side, opponent: side === 1 ? g.p2 : g.p1,
        result: g.winner === 0 ? "draw" : g.winner === side ? "win" : "loss" };
    });
    if (list.length) {
      $("games-note").textContent = (model ? "Historical trial" : mapName) + " · Open a replay to step through the game.";
      matchups(list, bots, gameList(list, bots, data.season));
    } else if (!bot) {
      $("games-title").parentElement.hidden = true;
    } else {
      $("games-note").textContent = micro
        ? "Micro tournament replays aren’t available."
        : model ? "None of its games are on the site yet."
        : "No tournament games published for " + mapName + " yet.";
    }
    people(data.people, Boolean(bot && playable));
  }

  load().catch(() => { $("status").textContent = "Couldn't load this bot. Try again."; });
})();
