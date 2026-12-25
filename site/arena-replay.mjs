// The arena stores replays as base64-encoded gzip. Only the header is
// needed for the match clock.
export function replayStream(encoded) {
  const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
  return new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
}

// Read the runner's Unix seconds once, at publication. An upload may be
// delayed or retried, and the game ID is assigned before the match starts.
export async function replayStart(encoded, minuteGame) {
  try {
    let header = "";
    for await (const chunk of replayStream(encoded).pipeThrough(new TextDecoderStream())) {
      header += chunk;
      const end = header.indexOf("\n");
      if (end >= 0) {
        const { started, players, seed } = JSON.parse(header.slice(0, end));
        if (minuteGame && (seed !== minuteGame.seed || players?.length !== 2 ||
            !players.every(p => p.turn_ms === 60000))) return null;
        const ms = started * 1000;
        return Number.isSafeInteger(started) && started > 0 && Number.isFinite(new Date(ms).getTime()) ? ms : null;
      }
      if (header.length > 65536) break;
    }
  } catch {
    // Replays without a readable header still have a result to display.
  }
  return null;
}

// Early 1 Minute games published directly by SQL can lack a start time.
// Only fetch those replays, after filtering and paging the games list.
export async function fillStartTimes(db, games) {
  const missing = new Map(games.filter(g => g.season === "islets-minute" && g.startedAt == null)
    .map(g => [g.name, g]));
  if (!missing.size) return;
  const { results } = await db.prepare(`SELECT name, replay FROM arena_games
    WHERE season='islets-minute' AND name IN (SELECT value FROM json_each(?))`)
    .bind(JSON.stringify([...missing.keys()])).all();
  for (const row of results) missing.get(row.name).startedAt = await replayStart(row.replay);
}
