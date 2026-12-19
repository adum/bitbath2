//! An untimed local seat. The web server reads one position at each change
//! of player and after each order. Only the finished replay sees both sides.

use super::{Stats, TurnRecord};
use bitbath_engine::Game;
use serde_json::{json, Value};
use std::io::{self, Write};

/// The Play page's board, masked like visibleBoard in site/challenges.mjs.
fn board(game: &Game, p: u8) -> Value {
    let sight = if game.player == p {
        game.visible_hexes().to_vec()
    } else {
        game.vision(p)
    };
    let seen = |h| sight[game.map.index(h)];
    let vis: String = sight
        .iter()
        .map(|&v| char::from(b'0' + if v { p } else { 0 }))
        .collect();
    let supply = game.rules.supply();
    let mut units = Vec::new();
    for u in &game.units {
        let mine = u.owner == p;
        if !mine && !seen(u.hex) {
            continue;
        }
        let flags = u.acted as u8 | (u.moved as u8) << 1 | (u.fresh as u8) << 2;
        let mut unit = json!([
            u.id,
            u.owner,
            game.rules.units[u.ty].code,
            u.hex.q,
            u.hex.r,
            u.hp,
            if mine { u.mp } else { 0 },
            if mine { flags } else { 0 },
            u.fort
        ]);
        if supply {
            unit.as_array_mut()
                .unwrap()
                .extend([json!(u.wheat), json!(u.bread), json!(u.rations), json!(u.carrier)]);
        }
        units.push(unit);
    }
    let mut cities = Vec::new();
    for c in &game.cities {
        let mut city = if seen(c.hex) {
            json!([c.owner, c.capturer, c.progress, c.built as u8])
        } else {
            json!([c.owner, 0, 0, 0])
        };
        if supply {
            city.as_array_mut()
                .unwrap()
                .push(json!(if seen(c.hex) { c.bread } else { 0 }));
        }
        cities.push(city);
    }
    let mine = p as usize - 1;
    let mut out = json!({"step":0, "round":game.round, "player":game.player, "vis":vis, "units":units,
                         "cities":cities, "gold":[0,0], "reply":[], "auto":[], "outcome":null});
    out["gold"][mine] = json!(game.gold[p as usize]);
    if supply {
        out["bread"] = json!([0, 0]);
        out["bread"][mine] = json!(game.bread_of(p));
        out["sites"] = Value::Array(
            game.sites
                .iter()
                .map(|s| json!([0, 0, 0, if seen(s.hex) { s.wheat } else { 0 }]))
                .collect(),
        );
    }
    out
}

pub(super) fn show(game: &Game, p: u8, time: u64, bank: u64, reply: &[String]) -> Result<(), String> {
    let mut message = json!({"board":board(game, p), "time_ms":time, "bank_ms":bank, "reply":reply});
    if game.player == p && reply.is_empty() {
        // Attack and capture reports come from the seat's normal protocol,
        // never from the opponent's orders or the full replay.
        let logs: Vec<_> = game
            .turn_message(0, 0)
            .into_iter()
            .filter(|s| s.starts_with("LOG "))
            .collect();
        message["logs"] = json!(logs);
    }
    let mut out = io::stdout().lock();
    writeln!(out, "{message}")
        .and_then(|_| out.flush())
        .map_err(|e| e.to_string())
}

pub(super) fn turn(
    game: &mut Game,
    stats: &mut Stats,
    time: u64,
    bank: u64,
) -> Result<(TurnRecord, Option<&'static str>), String> {
    stats.turns += 1;
    let mut rec = TurnRecord {
        player: game.player,
        round: game.round,
        ..TurnRecord::default()
    };
    let mut reply = Vec::new();
    // Only this untimed human seat accepts UNDO. Keep one baseline for
    // the current turn, advanced whenever an order reveals information.
    let mut baseline = game.clone();
    let mut first = 0;
    while game.outcome.is_none() {
        show(game, game.player, time, bank, &reply)?;
        let mut line = String::new();
        if io::stdin().read_line(&mut line).map_err(|e| e.to_string())? == 0 {
            return Err("local player disconnected".into());
        }
        let order = line.trim();
        match order {
            "END" => break,
            "RESIGN" => return Ok((rec, Some("resignation"))),
            _ => {}
        }
        if let Some(count) = order.strip_prefix("UNDO ") {
            let n = count.parse::<usize>().unwrap_or(0);
            if n == 0 || n > rec.orders.len() - first {
                reply = vec!["ERR undo cannot undo that action".into()];
            } else {
                rec.orders.truncate(rec.orders.len() - n);
                stats.orders -= n as u64;
                *game = baseline.clone();
                for kept in &rec.orders[first..] {
                    game.apply(kept);
                }
                reply = vec!["OK undone".into()];
            }
            continue;
        }
        if rec.orders.len() >= game.rules.c.max_orders_per_turn as usize
            || order.len() > game.rules.c.max_line_bytes as usize
        {
            reply = vec!["ERR limit order or turn too long".into()];
            stats.invalid += 1;
            continue;
        }
        reply = game.apply(order);
        if reply.last().is_some_and(|l| l.starts_with("ERR")) {
            rec.rejected += 1;
            stats.invalid += 1;
        }
        rec.orders.push(order.to_owned());
        stats.orders += 1;
        if reply.len() != 1 || !reply[0].starts_with("OK") || game.visible_hexes() != baseline.visible_hexes() {
            first = rec.orders.len();
            baseline = game.clone();
        }
    }
    Ok((rec, None))
}
