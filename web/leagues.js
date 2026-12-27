"use strict";
// Shared by the public pages, the Worker and the offline leaderboard.
const BitbathLeagues = (() => {
  const names = { fast: "Fast", minute: "1 Minute" };
  // Only new page visits default to 1 Minute. Existing games carry their own league.
  function pageLeague(params) {
    return params.get("map") === "micro" || params.get("league") === "fast" ? "fast" : "minute";
  }
  // Effort-specific bookmarks still open the shared 1 Minute profile.
  const luna = "gpt-6-luna-codex-hand";
  function profileId(id, league) {
    if (league !== "minute") return id;
    if (/^gpt-6-luna-[a-z]+-codex-hand$/.test(id)) return luna;
    return id.replace(/^(gemini-4-(?:carbon|neon))-(?:low|medium|high|xhigh)-agy-hand$/, "$1-agy-hand");
  }
  const groups = {
    competitors: ["human", "code", "agent"],
    benchmarks: ["coding-eval", "reasoning-eval", "reference"],
  };
  const types = {
    human: ["Human", "A person gives the orders and can take as long as they need in either league. Against a bot, only the human’s rating changes."],
    code: ["Code", "A program chooses every move without live help from an AI model. Its author can improve the code between games."],
    agent: ["Agent", "An AI develops its own code and can run it while reasoning through a turn. It can refine its code and strategy between games."],
    "coding-eval": ["Coding Eval", "An AI gets a set amount of time to build a bot. It can practice only against reference bots. The finished program plays on its own."],
    "reasoning-eval": ["Reasoning Eval", "An AI studies the board and gives orders directly. It can’t write or run code, even to check a move."],
    reference: ["Reference", "A bot with a known playing strength gives everyone a consistent opponent. Its rating stays the same as new results come in."],
  };
  const botType = kind => ({ entry: "coding-eval", guest: "code", sample: "code", hand: "reasoning-eval" })[kind] ??
    (Object.hasOwn(types, kind) ? kind : null);
  const isEval = type => type === "coding-eval" || type === "reasoning-eval";
  const fixed = type => type === "reference";
  const locked = player => fixed(player.type);
  const matches = (type, filter) => filter === "all" || filter === type ||
    (Object.hasOwn(groups, filter) && groups[filter].includes(type));
  const validFilter = key => key === "all" || Object.hasOwn(groups, key) || Object.hasOwn(types, key);
  // Keep the heading and all visible records in the same order.
  function recordFormat(rows) {
    const showDraws = rows.some(row => row.draws > 0);
    const number = new Intl.NumberFormat("en-US");
    return {
      label: showDraws ? "W–D–L" : "W–L",
      format({ wins, draws = 0, losses }) {
        return (showDraws ? [wins, draws, losses] : [wins, losses]).map(number.format).join("–");
      },
    };
  }
  // Pages that only need the league selection don't load the bot tables.
  const botNames = () => typeof BitbathBots !== "undefined" ? BitbathBots : require("./bot-names.js");
  function field(map, league) {
    const maps = typeof RankedMaps !== "undefined" ? RankedMaps : require("./ranked-maps.js");
    const bots = botNames();
    return maps.board(map, league).rows.map(row => ({
      ...row, id: row.bot, name: bots.name(row.bot), games: row.wins + row.draws + row.losses,
      type: botType(row.kind) ?? "code",
    }));
  }
  // Rank the whole field first. A filter never changes a player's position.
  function rank(players) {
    let position = 0, previous;
    return [...players].sort((a, b) => Math.round(b.rating) - Math.round(a.rating) ||
      a.name.localeCompare(b.name) || a.id.localeCompare(b.id)).map((p, i) => {
      const rating = Math.round(p.rating);
      if (previous !== rating) position = i + 1;
      previous = rating;
      return { ...p, rank: position };
    });
  }
  function link(p, map, league) {
    if (!p.account) return botNames().page(p.id, map, league);
    return "player.html?" + new URLSearchParams(map === "micro" ? { id: p.id, map } : { id: p.id, league });
  }
  async function load(map, league, signal) {
    const response = await fetch("/api/arena/standings?" + new URLSearchParams({ map, league }),
      { cache: "no-store", signal });
    if (!response.ok) throw new Error("Standings unavailable");
    return (await response.json()).players;
  }
  // Check again while choosing a game. Heartbeats alone shouldn't redraw
  // the picker or steal keyboard focus.
  function watchHosted(league, visible, render) {
    const url = "/api/hosted" + (league ? "?league=" + league : "");
    let previous, busy = false;
    async function check() {
      if (busy) return;
      busy = true;
      let data = null;
      try {
        const res = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(15000) });
        if (res.ok) data = await res.json();
      } catch {
        // A failed request isn't evidence that a previously listed host stopped.
      } finally {
        busy = false;
      }
      if (!data && previous) return;
      const signature = JSON.stringify([data?.bots, data?.offlineBots, data?.fastEvalRatings]);
      if (signature !== previous) {
        previous = signature;
        render(data);
      }
    }
    const refresh = () => { if (!document.hidden && visible()) check(); };
    window.addEventListener("focus", refresh);
    setInterval(refresh, 60000);
    return check();
  }
  return { names, pageLeague, luna, profileId, groups, types, botType, isEval, fixed, locked, matches, validFilter,
    recordFormat, field, rank, link, load, watchHosted };
})();
if (typeof module !== "undefined") module.exports = BitbathLeagues;
