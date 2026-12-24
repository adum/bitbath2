// The current runner protocol publishes estimates, not distributions. Seed a
// player's first game from the live estimate. Keep its full posterior while
// the site still agrees, including its game count, across restarts.
import { readFileSync } from "node:fs";
import { againstBot, againstHuman, estimate, normal } from "../site/rating-model.mjs";
import leagues from "../web/leagues.js";

const { seats, winner, previous, times } = JSON.parse(readFileSync(0, "utf8"));
const [a, b] = seats;
const score = winner === 0 ? .5 : Number(winner === 1);
const fixed = leagues.locked;
const adaptive = p => !leagues.isEval(p.type);
function weights(p) {
  const last = previous[p.id];
  if (last && last.games === p.games && last.rating === p.rating && last.deviation === p.deviation)
    return last.posterior;
  return normal(p.rating, p.deviation || 150);
}
const next = fixed(a) ? [null, againstBot(weights(b), a.rating, 1 - score, adaptive(b))]
  : fixed(b) ? [againstBot(weights(a), b.rating, score, adaptive(a)), null]
  : againstHuman(weights(a), weights(b), score, adaptive(a), adaptive(b));
const players = [], cache = {};
for (const [i, p] of seats.entries()) {
  if (fixed(p)) continue;
  const { elo: rating, deviation, interval } = estimate(next[i]);
  const { id, type, name, games } = p;
  const seconds = p.seconds == null ? times[i] : (p.seconds * games + times[i]) / (games + 1);
  players.push({ id, type, name, seconds, rating, deviation, interval });
  cache[id] = { games: games + 1, rating, deviation, posterior: next[i] };
}
process.stdout.write(JSON.stringify({ players, cache }));
