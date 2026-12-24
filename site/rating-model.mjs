import ranked from "../web/ranked-maps.js";
import leagues from "../web/leagues.js";
import thresholds from "../bench/rating-thresholds.json" with { type: "json" };

// Probability mass at each 5-point Elo step. Keep the whole distribution:
// the first few results can leave it very asymmetric.
const step = 5, radius = 600;
const grid = Array.from({ length: 2 * radius + 1 }, (_, i) => ranked.initial + (i - radius) * step);
const minimumDeviation = 80;
export const provisionalThreshold = thresholds.provisional;

// Clearing a provisional marker never prevents the next rating update.
export function ratingThreshold(_league, type) {
  return leagues.isEval(type) ? thresholds.evaluation : provisionalThreshold;
}

function normalize(weights) {
  const sum = weights.reduce((s, w) => s + w, 0);
  return weights.map(w => w / sum);
}

export function normal(center, deviation) {
  return normalize(grid.map(r => Math.exp(-0.5 * ((r - center) / deviation) ** 2)));
}

export const prior = normal(ranked.initial, 350);

function moments(weights) {
  const mean = weights.reduce((s, w, i) => s + w * grid[i], 0);
  const variance = weights.reduce((s, w, i) => s + w * (grid[i] - mean) ** 2, 0);
  return { mean, deviation: Math.sqrt(variance) };
}

export function estimate(weights) {
  const { mean, deviation } = moments(weights);
  function quantile(p) {
    let sum = 0;
    return grid.find((r, i) => (sum += weights[i]) >= p);
  }
  return { elo: Math.round(mean), deviation: Math.round(deviation), interval: [quantile(0.05), quantile(0.95)] };
}

function updated(weights, adaptive = true) {
  const posterior = normalize(weights);
  const { mean, deviation } = moments(posterior);
  // Keep established ratings responsive as people learn.
  return adaptive && deviation < minimumDeviation ? normal(mean, minimumDeviation) : posterior;
}

function likelihood(difference, score) {
  const odds = 10 ** (difference / 400);
  return (score === 1 ? odds : score === 0 ? 1 : Math.sqrt(odds)) / (1 + odds);
}

export function againstBot(weights, opponent, score, adaptive = true) {
  return updated(weights.map((w, i) => w * likelihood(grid[i] - opponent, score)), adaptive);
}

// Marginalize the same joint result for both humans. Precompute the likelihood
// for each possible difference, and skip negligible tails of the distributions.
export function againstHuman(a, b, score, adaptiveA = true, adaptiveB = true) {
  const offset = grid.length - 1;
  const chances = Array.from({ length: 2 * offset + 1 }, (_, i) => likelihood((i - offset) * step, score));
  const left = grid.map(() => 0), right = grid.map(() => 0);
  for (let i = 0; i < a.length; i++) {
    if (a[i] < 1e-15) continue;
    for (let j = 0; j < b.length; j++) {
      if (b[j] < 1e-15) continue;
      const mass = a[i] * b[j] * chances[i - j + offset];
      left[i] += mass;
      right[j] += mass;
    }
  }
  return [updated(left, adaptiveA), updated(right, adaptiveB)];
}
