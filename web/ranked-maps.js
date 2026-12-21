"use strict";

const RankedMaps = (() => {
  const names = { islets: "Islets", micro: "Micro" };
  const ladders = {
    islets: typeof ISLETS_STANDINGS !== "undefined" ? ISLETS_STANDINGS : require("./islets-standings.js"),
    micro: typeof MICRO_STANDINGS !== "undefined" ? MICRO_STANDINGS : require("./standings.js"),
  };
  const initial = 1000;
  // The starting 1 Minute field shares only the reference programs and their
  // calibration. Keep a separate, frozen copy so a Fast rerun can't move it.
  const minute = { season: "islets-minute", anchor: { bot: "naval", rating: 1000 },
    rows: Object.entries({ trident: 1735, breakwater: 1668, armada: 1582, brigantine: 1277,
      naval: 1000, forager: 605, supply: 138 }).map(([bot, rating]) =>
      ({ bot, rating, kind: "reference", wins: 0, draws: 0, losses: 0 })) };
  function validLeague(map, league) {
    return league === "fast" || (map === "islets" && league === "minute");
  }
  function board(map, league = "fast") {
    return league === "minute" ? minute : ladders[map];
  }
  function opponentElo(map, bot, league = "fast") {
    const row = board(map, league).rows.find(r => r.bot === bot);
    return row ? Math.round(row.rating) : initial;
  }
  function turnClock(league, rules, last) {
    if (league === "minute") return { time: 60000, bank: 0 };
    const increment = rules.time_increment_ms ?? 1000;
    let bank = rules.time_bank_ms ?? 10000;
    if (last) {
      const spare = increment - last.used_ms;
      const change = spare > 0 ? Math.floor(spare * (rules.time_keep_pct ?? 50) / 100) : spare;
      bank = Math.max(0, Math.min(rules.time_bank_cap_ms ?? 20000, last.bank_ms + change));
    }
    return { time: bank + increment, bank };
  }
  return { names, initial, opponentElo, validLeague, board, turnClock };
})();
if (typeof module !== "undefined") module.exports = RankedMaps;
