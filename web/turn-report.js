// The recap is built from a seat's observations, never the other player's orders.
// Shared by the browser and the referee for human and hosted games.
"use strict";

const BitbathTurnReport = (() => {
  function snapshot(world, seat, board) {
    const own = [], visible = [];
    for (const u of board.units) {
      if (u[1] === seat) own.push(u);
      else if (!u[12] && (Number(board.vis[world.index([u[3], u[4]])]) & seat))
        visible.push(u.slice(0, 5)); // id, seat, type and the hex actually in sight
    }
    return { own, visible };
  }

  function report(before, after, lines) {
    return {
      before: before?.own || [], after: after.own,
      logs: lines.filter(line => line.startsWith("LOG ")).map(line => line.split(" ").slice(1)),
      sight: before ? [before.visible, after.visible] : null,
    };
  }

  function summarize(world, seat, data) {
    const events = [];
    const byId = units => new Map(units.map(u => [u[0], u]));
    const before = byId(data.before), after = byId(data.after);
    const hp = new Map(data.before.map(u => [u[0], u[5]]));
    const name = code => world.unitTypes[code]?.name || "unit";
    const hex = u => [u[3], u[4]];
    const lost = new Set(), destroyed = new Set();
    let attacks = 0, damage = 0, cities = 0;

    for (const t of data.logs) {
      if (t[0] === "HIT") {
        const attacker = +t[1], from = [+t[3], +t[4]], id = +t[5], left = +t[6];
        const unit = before.get(id) || after.get(id);
        const prior = hp.get(id), dealt = prior == null ? 0 : Math.max(0, prior - left);
        hp.set(id, left);
        attacks++;
        damage += dealt;
        if (!left) lost.add(id);
        if (+t[7] === 0) destroyed.add(attacker);
        const result = !left ? "Destroyed" : dealt ? "−" + dealt + " HP" : left + " HP";
        const detail = "Hit by " + name(t[2]) + " " + attacker + " at (" + from.join(", ") + ")\n" +
          (prior == null ? "" : prior + " → " + left + " HP · ") +
          (+t[7] === 0 ? "Attacker destroyed" : "Attacker " + t[7] + " HP");
        events.push({ kind: "hit", id, type: unit?.[2], at: unit ? hex(unit) : from, from,
          title: name(unit?.[2]) + " " + id, detail, result, lost: !left, retaliation: +t[7] === 0 });
      } else if (t[0] === "CITY" || t[0] === "SITE") {
        const city = t[0] === "CITY", place = (city ? world.cities : world.sites)[+t[1]];
        if (!place) continue;
        const ours = +t[2] === seat;
        const title = (city ? "City " : "Site ") + t[1];
        if (city && ours) cities++;
        events.push({ kind: "capture", at: [place.q, place.r], title, result: ours ? "Lost" : "Captured",
          detail: ours ? "Taken from you" : "Taken from neutral control" });
      }
    }

    // Passengers can die without being attacked. Hunger is resolved after combat.
    if (world.supply) for (const [id, u] of before) {
      if (lost.has(id)) continue;
      const now = after.get(id), title = name(u[2]) + " " + id;
      if (!now) {
        const sunk = u[12] && !after.has(u[12]);
        lost.add(id);
        events.push({ kind: "loss", at: hex(u), type: u[2], title, lost: true,
          result: sunk ? "Lost at sea" : "Starved", detail: sunk ? "Went down with its transport" : "Ran out of rations" });
      } else if (!now[11]) {
        const loss = hp.get(id) - now[5];
        if (!u[11] && loss <= 0) continue;
        events.push({ kind: "supply", at: hex(now), title, result: loss > 0 ? "−" + loss + " HP" : "Hungry",
          detail: loss > 0 ? "Starving · " + now[5] + " HP left" : "Out of rations" });
      }
    }

    // Only the endpoints are known. Losing sight is not evidence of a kill.
    if (data.sight) {
      const old = byId(data.sight[0]), current = byId(data.sight[1]);
      for (const [id, u] of current) {
        const was = old.get(id);
        if (was && was[3] === u[3] && was[4] === u[4]) continue;
        events.push({ kind: "sight", at: hex(u), previous: was && hex(was),
          title: "Enemy " + name(u[2]), result: was ? "Moved" : "Spotted",
          detail: (was ? "Previously at (" + hex(was).join(", ") + "), now" : "Now visible") + " at (" + hex(u).join(", ") + ")" });
      }
      for (const [id, u] of old) if (!current.has(id) && !destroyed.has(id)) {
        events.push({ kind: "gone", at: hex(u), title: "Enemy " + name(u[2]), result: "Out of sight",
          detail: "Last seen at (" + hex(u).join(", ") + ")" });
      }
    }
    // The first nonzero total is also the compact summary beside Replay.
    return { events, tally: [
      [cities === 1 ? "city lost" : "cities lost", cities, true],
      [lost.size === 1 ? "unit lost" : "units lost", lost.size, true],
      [destroyed.size === 1 ? "enemy lost" : "enemies lost", destroyed.size, false],
      [attacks === 1 ? "attack" : "attacks", attacks, true], ["damage", damage, true]] };
  }

  // The automatic pass has a fixed time budget. Prefer losses and captures
  // to contact changes on crowded hexes. The review always has every event.
  function highlights(events) {
    const rank = e => e.lost || e.kind === "capture" ? 4 : e.kind === "hit" ? 3 : e.kind === "supply" ? 2 : 1;
    const spots = new Map();
    for (const e of events) {
      const key = e.at.join();
      if (!spots.has(key) || rank(e) > rank(spots.get(key))) spots.set(key, e);
    }
    return [...spots.values()].sort((a, b) => rank(b) - rank(a)).slice(0, 10);
  }

  return { snapshot, report, summarize, highlights };
})();

if (typeof module !== "undefined") module.exports = BitbathTurnReport;
