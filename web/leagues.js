"use strict";
// Shared by the public pages, the Worker and the offline leaderboard.
const BitbathLeagues = (() => {
  const maps = typeof RankedMaps !== "undefined" ? RankedMaps : require("./ranked-maps.js");
  const bots = typeof BitbathBots !== "undefined" ? BitbathBots : require("./bot-names.js");
  const names = { fast: "Fast", minute: "1 Minute" };
  const groups = {
    competitors: ["human", "code", "agent"],
    benchmarks: ["coding-eval", "reasoning-eval", "reference"],
  };
  const types = {
    human: ["Human", "People play without a clock. Against a bot, only the human’s rating changes."],
    code: ["Code", "The author can improve the program between games. The program chooses every order on its own."],
    agent: ["Agent", "Each agent develops its own code, reasons during play and can keep what it learns between games."],
    "coding-eval": ["Coding Eval", "A model gets a fixed development budget and only reference bots for practice. Its finished program plays the games."],
    "reasoning-eval": ["Reasoning Eval", "A model reads the position and issues orders directly. It can’t write or run code."],
    reference: ["Reference", "An established bot provides a fixed point of comparison for this league."],
  };
  const fixed = type => groups.benchmarks.includes(type);
  const matches = (type, filter) => filter === "all" || filter === type ||
    (Object.hasOwn(groups, filter) && groups[filter].includes(type));
  const validFilter = key => key === "all" || Object.hasOwn(groups, key) || Object.hasOwn(types, key);
  function field(map, league) {
    return maps.board(map, league).rows.map(row => ({
      ...row, id: row.bot, name: bots.name(row.bot), games: row.wins + row.draws + row.losses,
      type: row.kind === "entry" ? "coding-eval" : row.kind === "reference" ? "reference" : "code",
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
    return p.account ? "player.html?" + new URLSearchParams({ id: p.id, league }) : bots.page(p.id, map, league);
  }
  async function load(map, league, signal) {
    const response = await fetch("/api/arena/standings?" + new URLSearchParams({ map, league }),
      { cache: "no-store", signal });
    if (!response.ok) throw new Error("Standings unavailable");
    return (await response.json()).players;
  }
  return { names, groups, types, fixed, matches, validFilter, field, rank, link, load };
})();
if (typeof module !== "undefined") module.exports = BitbathLeagues;
