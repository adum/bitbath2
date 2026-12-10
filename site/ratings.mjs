import ranked from "../web/ranked-maps.js";

// Execute in the same transaction as the result. D1 serializes writers, so
// two finishes on the same ladder always use successive human ratings.
export function settleRating(db, id, owner) {
  return db.prepare(`WITH match AS (
    SELECT g.id, g.account_id, g.map_name, g.opponent_elo,
      CASE g.outcome WHEN 'win' THEN 1.0 WHEN 'draw' THEN 0.5 ELSE 0.0 END AS score,
      COALESCE((SELECT elo_after FROM rating_changes r WHERE r.account_id = g.account_id
        AND r.map_name = g.map_name ORDER BY r.id DESC LIMIT 1), ?) AS previous
    FROM games g WHERE g.id = ? AND g.account_id = ? AND g.second_account_id IS NULL AND g.outcome IS NOT NULL AND g.opponent_elo IS NOT NULL
  ) INSERT INTO rating_changes (game_id, account_id, map_name, elo_before, elo_after)
    SELECT id, account_id, map_name, previous,
      previous + CAST(ROUND(32 * (score - 1.0 / (1 + POW(10, (opponent_elo - previous) / 400.0)))) AS INTEGER)
    FROM match WHERE 1 ON CONFLICT(game_id, account_id) DO NOTHING`).bind(ranked.initial, id, owner);
}

// Read both pre-game ratings in one statement so the same Elo transfer is
// applied to both players. A retried finish cannot create another transfer.
export function settleHumanRatings(db, id, writeId) {
  return db.prepare(`WITH scores AS MATERIALIZED (
    SELECT g.*, COALESCE((SELECT elo_after FROM rating_changes WHERE account_id=g.account_id
      AND map_name=g.map_name ORDER BY id DESC LIMIT 1), ?) AS a,
      COALESCE((SELECT elo_after FROM rating_changes WHERE account_id=g.second_account_id
      AND map_name=g.map_name ORDER BY id DESC LIMIT 1), ?) AS b
    FROM games g WHERE g.id=? AND g.api_write_id=? AND g.outcome IS NOT NULL AND g.opponent_elo IS NOT NULL
  ), change AS MATERIALIZED (SELECT *, CAST(ROUND(32*((CASE outcome WHEN 'win' THEN 1.0
      WHEN 'draw' THEN 0.5 ELSE 0 END) - 1.0/(1+POW(10,(b-a)/400.0)))) AS INTEGER) AS delta FROM scores)
    INSERT OR IGNORE INTO rating_changes(game_id,account_id,map_name,elo_before,elo_after)
    SELECT id,account_id,map_name,a,a+delta FROM change UNION ALL
    SELECT id,second_account_id,map_name,b,b-delta FROM change`).bind(ranked.initial, ranked.initial, id, writeId);
}

export async function personalRatings(db, id) {
  const { results } = await db.prepare(`SELECT r.map_name AS map, r.elo_after AS elo, latest.games
    FROM (SELECT MAX(id) AS last, COUNT(*) AS games FROM rating_changes WHERE account_id = ? GROUP BY map_name) latest
    JOIN rating_changes r ON r.id = latest.last`).bind(id).all();
  return Object.fromEntries(Object.entries(ranked.names).map(([id, name]) => {
    const row = results.find(r => r.map === name);
    return [id, { elo: row?.elo ?? ranked.initial, games: row?.games ?? 0 }];
  }));
}

export function rankedStandings(db) {
  return db.prepare(`WITH latest AS (
    SELECT MAX(id) AS last, COUNT(*) AS games FROM rating_changes GROUP BY account_id, map_name
  ), ladder AS (
    SELECT a.id AS playerId, a.name, r.map_name AS map, r.elo_after AS elo, latest.games,
      RANK() OVER (PARTITION BY r.map_name ORDER BY r.elo_after DESC) AS rank
    FROM latest JOIN rating_changes r ON r.id = latest.last JOIN accounts a ON a.id = r.account_id
  ) SELECT * FROM ladder WHERE rank <= 100 ORDER BY map, rank, games DESC, name COLLATE NOCASE`);
}

// The ledger includes one row per account at settlement, including both seats
// of a rated challenge. Use it for eligibility, win rate and the latest Elo.
export async function ratedAccounts(db, mapName) {
  const { results } = await db.prepare(`WITH records AS (
    SELECT r.account_id, MAX(r.id) AS latest, COUNT(*) AS games,
      SUM(CASE WHEN (r.account_id = g.account_id AND g.outcome = 'win')
                    OR (r.account_id = g.second_account_id AND g.outcome = 'loss')
               THEN 1 ELSE 0 END) AS wins
    FROM rating_changes r JOIN games g ON g.id = r.game_id
    WHERE r.map_name = ? GROUP BY r.account_id
  )
  SELECT a.id, a.name, last.elo_after AS rating, records.games, records.wins
  FROM records JOIN accounts a ON a.id = records.account_id
    JOIN rating_changes last ON last.id = records.latest
  ORDER BY rating DESC, a.name COLLATE NOCASE, a.id`).bind(mapName).all();
  return results;
}
