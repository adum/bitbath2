// @ts-check
// Shared by the Play page and the tutorial's miniature Islets maps.
"use strict";

const BitbathRules = (() => {
  /**
   * The strategic ruleset (STRATEGIC.md): bread in place of gold, sites,
   * wagons, rations, and ships. These are the rules of
   * configs/strategic.toml, without its map.
   */
  const STRATEGIC = [
    "time_bank_ms = 10000", "time_increment_ms = 2000", "time_bank_cap_ms = 20000",
    "supply = 1", "start_bread = 300", "city_bread = 10",
    "site_output_min = 20", "site_output_max = 100", "site_cap_min = 400", "site_cap_max = 3000",
    "cargo_max = 1000", "passengers_max = 4",
    "ration_max = 60", "eat_base = 1", "eat_move = 1", "eat_attack = 1", "ration_cost = 5", "starve_hp = 10",
    'start_units = "I,I,S,W"',
    'terrain.R = "site 1 0 0 0"',
    'unit.W = "wagon 100 100 4 2 1 1 carry"',
    "damage.I.W = 70", "damage.P.W = 60", "damage.K.W = 90", "damage.A.W = 70", "damage.S.W = 40",
    "terrain.water.naval_move_cost = 1",
    'unit.T = "transport 150 100 6 2 1 1 naval,transport"',
    'unit.G = "galley 200 100 5 3 1 1 naval,zoc"',
    "damage.A.T = 40", "damage.A.G = 40",
    "damage.G.I = 25", "damage.G.P = 25", "damage.G.K = 25", "damage.G.A = 30", "damage.G.S = 35", "damage.G.W = 50", "damage.G.T = 80", "damage.G.G = 55",
  ].join("\n");

  /** A map under the strategic rules. @param {string} map its own config lines */
  const strategic = (map) => STRATEGIC + "\n" + map;
  const islets = strategic('map_layout = "islands"\nmap_width = 24\nmap_height = 18\nneutral_cities = 2\nsites = 4\nround_limit = 300\ntime_increment_ms = 1000\nsite_output_min = 10\nsite_output_max = 50\nsite_cap_min = 200\nsite_cap_max = 1500\nration_cost = 2\ncapture_points = 250\nunit.K.cost = 150\nunit.T.move = 5');
  return { strategic, islets };
})();
