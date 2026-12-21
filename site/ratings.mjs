import ranked from "../web/ranked-maps.js";
import { againstBot, againstHuman, estimate, prior, provisionalThreshold } from "./rating-model.mjs";

const initial = estimate(prior);
const upgraded = new WeakSet();
const gameColumns = "g.id, g.account_id, g.second_account_id, g.map_name, g.league, g.human_seat, g.opponent_elo, g.outcome";

async function ratingWrites(db, game) {
  const { id, account_id: owner, second_account_id: other, map_name: map, league, outcome } = game;
  const players = other ? [owner, other] : [owner];
  const { results } = await db.prepare(`SELECT id, account_id, game_number, elo_after, posterior
    FROM rating_changes WHERE account_id IN (?, ?) AND map_name = ? AND league = ? AND posterior IS NOT NULL`)
    .bind(owner, other, map, league).all();
  // A simultaneous replay may have already processed this game.
  if (game.legacyId && results.some(r => r.id >= game.legacyId)) return [];
  const previous = players.map(player => results.find(r => r.account_id === player));
  const [a, b] = previous.map(row => row ? JSON.parse(row.posterior) : prior);
  const score = outcome === "win" ? 1 : outcome === "draw" ? 0.5 : 0;
  const next = other ? againstHuman(a, b, score) : [againstBot(a, game.opponent_elo, score)];
  const writes = [];
  for (const [i, player] of players.entries()) {
    const last = previous[i], { elo, deviation, interval } = estimate(next[i]);
    const values = [last?.elo_after ?? ranked.initial, elo, (last?.game_number ?? 0) + 1,
      deviation, ...interval, JSON.stringify(next[i])];
    if (game.legacyId) {
      writes.push(db.prepare(`UPDATE rating_changes SET elo_before=?, elo_after=?, game_number=?,
        deviation=?, rating_low=?, rating_high=?, posterior=?
        WHERE game_id=? AND account_id=? AND game_number IS NULL`).bind(...values, id, player));
    } else {
      // The result write may have lost a race, been superseded or been retried.
      writes.push(db.prepare(`INSERT INTO rating_changes (game_id, account_id, map_name, league, elo_before,
        elo_after, game_number, deviation, rating_low, rating_high, posterior)
        SELECT id, ?, map_name, league, ?, ?, ?, ?, ?, ?, ? FROM games
        WHERE id=? AND outcome=? AND account_id=? AND map_name=? AND league=? AND opponent_elo=?
        AND NOT EXISTS (SELECT 1 FROM rating_changes WHERE game_id=? AND account_id=?)`)
        .bind(player, ...values, id, outcome, owner, map, league, game.opponent_elo, id, player));
    }
    // Only the latest result needs the full distribution. Keep all historical summaries.
    if (last) writes.push(db.prepare(`UPDATE rating_changes SET posterior=NULL
      WHERE id=? AND id < (SELECT id FROM rating_changes WHERE game_id=? AND account_id=?)`)
      .bind(last.id, id, player));
  }
  return writes;
}

// Replay only the old rating ledger in settlement order, once per game.
// Each batch advances the checkpoint for both seats together and can be resumed.
export async function backfillRatings(db) {
  if (upgraded.has(db)) return;
  for (;;) {
    const { results } = await db.prepare(`SELECT r.id AS legacyId, ${gameColumns}
      FROM rating_changes r JOIN games g ON g.id=r.game_id AND g.account_id=r.account_id
      WHERE r.game_number IS NULL AND g.outcome IS NOT NULL AND g.opponent_elo IS NOT NULL
      ORDER BY r.id LIMIT 10`).all();
    for (const game of results) {
      const writes = await ratingWrites(db, game);
      if (writes.length) await db.batch(writes);
    }
    if (results.length < 10) {
      upgraded.add(db);
      return;
    }
  }
}

// Atomically save the game, both ratings and any response reads. If another
// game finishes between reading and writing a player's posterior, the unique
// sequence index rolls back this entire batch. Recompute from the new state.
export async function resultBatch(db, writes, id, winner, reads = [], newGame = null) {
  if (winner == null) return db.batch([...writes, ...reads]);
  await backfillRatings(db);
  const game = await db.prepare(`SELECT ${gameColumns} FROM games g WHERE id=?`).bind(id).first() ?? newGame;
  // A browser can send the result while the header is still in flight.
  // Let it retry instead of risking an unscored finish if the header arrives now.
  if (!game) return null;
  if (game.opponent_elo == null || game.outcome) return db.batch([...writes, ...reads]);
  game.outcome = winner === 0 ? "draw" : winner === game.human_seat ? "win" : "loss";
  for (let attempt = 0; ; attempt++) {
    const ratings = await ratingWrites(db, game);
    try {
      return await db.batch([...writes, ...ratings, ...reads]);
    } catch (error) {
      if (attempt >= 4 || !/rating_changes\.game_number/.test(error + " " + error.cause)) throw error;
    }
  }
}

export function withUncertainty({ rating_low, rating_high, ...row }) {
  return { ...row, interval: [rating_low, rating_high], provisional: row.deviation > provisionalThreshold };
}

export async function personalRatings(db, id) {
  const { results } = await db.prepare(`SELECT r.map_name AS map, r.league, r.elo_after AS elo, latest.games,
      r.deviation, r.rating_low, r.rating_high
    FROM (SELECT MAX(id) AS last, COUNT(*) AS games FROM rating_changes WHERE account_id = ? GROUP BY map_name, league) latest
    JOIN rating_changes r ON r.id = latest.last`).bind(id).all();
  const ladders = { ...ranked.names, minute: "Islets" };
  return Object.fromEntries(Object.entries(ladders).map(([id, name]) => {
    const row = results.find(r => r.map === name && r.league === (id === "minute" ? "minute" : "fast"));
    if (!row) return [id, { ...initial, games: 0, provisional: true }];
    const { map, league, ...rating } = row;
    return [id, withUncertainty(rating)];
  }));
}

export function rankedStandings(db) {
  return db.prepare(`WITH latest AS (
    SELECT MAX(id) AS last, COUNT(*) AS games FROM rating_changes GROUP BY account_id, map_name, league
  ), ladder AS (
    SELECT a.id AS playerId, a.name, r.map_name AS map, r.league, r.elo_after AS elo, latest.games,
      r.deviation, r.rating_low, r.rating_high,
      RANK() OVER (PARTITION BY r.map_name, r.league ORDER BY r.elo_after DESC) AS rank
    FROM latest JOIN rating_changes r ON r.id = latest.last JOIN accounts a ON a.id = r.account_id
  ) SELECT * FROM ladder WHERE rank <= 100 ORDER BY map, rank, games DESC, name COLLATE NOCASE`);
}

// The ledger includes one row per account at settlement, including both seats
// of a rated challenge. Use it for eligibility, win rate and the latest Elo.
export async function ratedAccounts(db, mapName, league = "fast", records = false) {
  const { results } = await db.prepare(`WITH records AS (
    SELECT r.account_id, MAX(r.id) AS latest, COUNT(*) AS games,
      SUM(g.outcome = 'draw') AS draws,
      MIN(g.api_revision IS NOT NULL AND g.second_account_id IS NULL AND g.hosted_bot IS NULL) AS apiOnly,
      SUM(CASE WHEN (r.account_id = g.account_id AND g.outcome = 'win')
                    OR (r.account_id = g.second_account_id AND g.outcome = 'loss')
               THEN 1 ELSE 0 END) AS wins
    FROM rating_changes r JOIN games g ON g.id = r.game_id
    WHERE r.map_name = ? AND r.league = ? GROUP BY r.account_id
  )
  SELECT a.id, a.name, last.elo_after AS rating, records.games, records.wins,
    last.deviation, last.rating_low, last.rating_high, records.draws, records.apiOnly
  FROM records JOIN accounts a ON a.id = records.account_id
    JOIN rating_changes last ON last.id = records.latest
  ORDER BY rating DESC, a.name COLLATE NOCASE, a.id`).bind(mapName, league).all();
  return results.map(({draws, apiOnly, ...row}) => ({
    ...withUncertainty(row),
    ...(records ? { draws, losses: row.games - row.wins - draws, type: apiOnly ? "code" : "human" } : {}),
  }));
}
