"use strict";

const RankedMaps = (() => {
  const names = { islets: "Islets", micro: "Micro" };
  const ladders = {
    islets: typeof ISLETS_STANDINGS !== "undefined" ? ISLETS_STANDINGS : require("./islets-standings.js"),
    micro: typeof MICRO_STANDINGS !== "undefined" ? MICRO_STANDINGS : require("./standings.js"),
  };
  const initial = 1000;
  function opponentElo(map, bot) {
    const row = ladders[map].rows.find(r => r.bot === bot);
    return row ? Math.round(row.rating) : initial;
  }
  return { names, initial, opponentElo };
})();
if (typeof module !== "undefined") module.exports = RankedMaps;
